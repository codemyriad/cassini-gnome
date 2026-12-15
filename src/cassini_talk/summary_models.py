# SPDX-License-Identifier: GPL-3.0-or-later
"""Adapt the local tier catalog to Cassini's verified desktop model store."""

import json
import shutil
from pathlib import Path

from . import local_llm
from .model_download import ModelStore, installed_packaging, user_agent

TIERS = sorted(json.loads(local_llm.CATALOG.read_bytes())["tiers"], key=lambda t: -t["rank"])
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
    if not directory.is_dir():
        return None, "missing", None
    hardware = local_llm.probe(directory)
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
            path = directory / identifier / revision / name
        elif not path.is_file():
            # Trusted loose weights are for the explicit developer preview only.
            continue
        model["path"] = path
        if identifier == target:
            target = None
        return model, "" if shutil.which("llama-server") else "server", target
    return None, reason, target


def download_error(error):
    import errno
    import socket
    from urllib.error import URLError

    from .model_download import InsufficientSpace

    reason = error.reason if isinstance(error, URLError) else error
    code = getattr(reason, "errno", None)
    if isinstance(reason, TimeoutError) or code == errno.ETIMEDOUT:
        return "timeout"
    if isinstance(reason, socket.gaierror) or code in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN):
        return "offline"
    if isinstance(reason, InsufficientSpace) or code == errno.ENOSPC:
        return "insufficientDisk"
    return "downloadFailed"
