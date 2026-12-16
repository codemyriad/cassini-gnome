# SPDX-License-Identifier: GPL-3.0-or-later
"""Adapt the local tier catalog to Zirmeto's verified desktop model store."""

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from . import local_llm
from .model_download import (
    ModelStore,
    installed_packaging,
    legacy_model_root,
    model_directory,
    model_root,
    recording_reserve,
    user_agent,
)
from .model_manifest import Artifact, Model, ModelFile

_title_lock = Lock()

CATALOG = json.loads(local_llm.CATALOG.read_bytes())
TITLE = CATALOG["title_only_model"]
TITLE_ID = TITLE["id"]
TIERS = sorted(CATALOG["tiers"], key=lambda t: -t["rank"])
PINS = json.loads(Path(__file__).with_name("models.json").read_bytes())["models"]


def store(directory, version):
    return ModelStore(root=directory, user_agent=user_agent(version, installed_packaging()))


def download(directory, version, identifier, cancelled):
    # A catalog recommendation alone is never permission to contact dist.
    pin = PINS[identifier]
    revision = pin["source_sha256"]
    name = identifier + ".gguf"
    expected = pin["files"][name]
    storage = store(directory, version)
    if identifier == TITLE_ID:
        status = title_status(directory, version, cancelled)
        if status.reason:
            raise TitleUnavailable(status.reason)
        if not TITLE["download_enabled"]:
            raise ValueError("Title download disabled")
        if status.present:
            return status.model["path"].parent
    manifest = storage.fetch_manifest(cancelled=cancelled)
    model = manifest.model(identifier, revision)
    if len(model.files) != 1 or model.files[0].path != name or model.license != pin["license"]:
        raise ValueError("Unexpected summary model")
    artifact = model.files[0].artifact
    if (artifact.size, artifact.sha256, artifact.uncompressed_size, artifact.uncompressed_sha256, artifact.url) != (
        expected["downloadBytes"],
        expected["artifactSHA256"],
        expected["size"],
        expected["sha256"],
        expected["url"],
    ):
        raise ValueError("Summary artifact differs from desktop pin")
    return storage.download(identifier, revision, manifest=manifest, cancelled=cancelled)


def inspect_models(directory, tier, version, cancelled):
    probe_root = directory
    if directory == model_root() and not directory.is_dir():
        probe_root = legacy_model_root()
    if not probe_root.is_dir():
        return None, "missing", None
    hardware = local_llm.probe(probe_root)
    target = None
    reason = "insufficientRam"
    for entry in TIERS:
        if tier not in ("auto", entry["id"]):
            continue
        model = local_llm.select(hardware, tier=entry["id"], installed=True)
        if not model:
            continue
        identifier = model["id"]
        if reason == "insufficientRam":
            reason = "insufficientDisk"
        if hardware.disk >= entry["min_disk_gib"] and reason != "missing":
            reason = "missing"
            if identifier in PINS:
                target = identifier
        name = identifier + ".gguf"
        path = directory / name
        if pin := PINS.get(identifier):
            revision = pin["source_sha256"]
            file = pin["files"][name]
            if not store(directory, version).installed(
                identifier, revision, expected_files={name: (file["size"], file["sha256"])}, cancelled=cancelled
            ):
                continue
            path = model_directory(identifier, revision, directory) / name
        elif not path.is_file():
            # Trusted loose weights are for the explicit developer preview only.
            continue
        model["path"] = path
        if identifier == target:
            target = None
        return model, "" if shutil.which("llama-server") else "server", target
    return None, reason, target


class TitleUnavailable(RuntimeError):
    pass


def download_error(error):
    import errno
    import socket
    from urllib.error import URLError

    from .model_download import InsufficientSpace

    if isinstance(error, TitleUnavailable):
        return str(error)
    reason = error.reason if isinstance(error, URLError) else error
    code = getattr(reason, "errno", None)
    if isinstance(reason, TimeoutError) or code == errno.ETIMEDOUT:
        return "timeout"
    if isinstance(reason, socket.gaierror) or code in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN):
        return "offline"
    if isinstance(reason, InsufficientSpace) or code == errno.ENOSPC:
        return "insufficientDisk"
    return "downloadFailed"


@dataclass(frozen=True)
class TitleStatus:
    present: bool
    reason: str
    model: dict | None = None


def title_plan(storage, cancelled):
    # Reconstruct the single-file model locally. Status probes must never fetch a manifest.
    pin = PINS[TITLE_ID]
    name = TITLE["filename"]
    file = pin["files"][name]
    url = file["url"]
    artifact = Artifact(
        urlsplit(url).path.lstrip("/"), url, file["downloadBytes"], file["artifactSHA256"], file["size"], file["sha256"]
    )
    model = Model(TITLE_ID, pin["source_sha256"], TITLE_ID, pin["license"], (ModelFile(name, artifact, True),), "", "")
    return storage.plan(model, cancelled=cancelled)


def title_resources(storage, installed, cancelled=None):
    if installed:
        # Only recheck the recording reserve here. title_status verifies the receipt and hashes once.
        usage = storage.disk_usage(
            legacy_model_root() if storage.root == model_root() and not storage.root.exists() else storage.root
        )
        if usage.free < recording_reserve(usage.total):
            return "titles.disk"
    else:
        plan = title_plan(storage, cancelled)
        if plan.free_bytes < plan.reserve_bytes + plan.required_bytes:
            return "titles.disk"
    # CPU-only 4k context. Leave headroom for KV, compute buffers and the process.
    if local_llm.available_ram() < 2:
        return "titles.ram"
    if not shutil.which("llama-server"):
        return "summary.server"
    return ""


def title_status(directory, version, cancelled):
    """Local only. Even corrupt or currently ineligible installs can be removed."""
    with _title_lock:
        return _title_status(directory, version, cancelled)


def _title_status(directory, version, cancelled):
    storage = store(directory, version)
    pin = PINS[TITLE_ID]
    revision = pin["source_sha256"]
    name = TITLE["filename"]
    file = pin["files"][name]
    final = model_directory(TITLE_ID, revision, directory)
    present = final.is_dir()
    reason = title_resources(storage, present, cancelled)
    if not reason and not local_llm.supports_titles():
        reason = "summary.server"
    if not present or reason:
        return TitleStatus(present, reason)
    if not storage.installed(
        TITLE_ID, revision, expected_files={name: (file["size"], file["sha256"])}, cancelled=cancelled
    ):
        return TitleStatus(True, "titles.invalid")
    model = dict(
        id=TITLE_ID,
        path=final / name,
        text_only=True,
        ctx_size=4096,
        gpu=False,
        kv_cache="f16",
        flash_attn=True,
        thinking_budget=0,
        temperature=0.0,
    )
    return TitleStatus(True, "", model)


def remove_title(directory, version, cancelled):
    with _title_lock:
        store(directory, version).remove(TITLE_ID, PINS[TITLE_ID]["source_sha256"], cancelled=cancelled)
