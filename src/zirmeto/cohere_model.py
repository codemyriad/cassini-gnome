# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1287/D-1288 Cohere Transcribe 2 Nano Q4_K_M identity and raw file pin."""

import json
import os
from pathlib import Path

from .file_checks import matches_sha256, regular_input

MODEL_ID = "cohere-transcribe-2-nano-q4km-v1"
FINAL_PROFILE = "cohere-vad-final-v1"
CJK_PROFILE = "cohere-vad-final-v1-cjk1"
_PINS = json.loads(Path(__file__).with_name("models.json").read_text())["models"]
PIN = _PINS[MODEL_ID]
REVISION = PIN["source_sha256"]
MODEL_TAG = MODEL_ID + "@" + REVISION
GGUF_FILENAME = "cohere-transcribe-2.0-nano-Q4_K_M.gguf"
FILES = {name: (p["size"], p["sha256"], p["downloadBytes"]) for name, p in PIN["files"].items()}
DOWNLOAD_BYTES = sum(value[2] for value in FILES.values())
INSTALLED_BYTES = sum(value[0] for value in FILES.values())
ARTIFACT_KEY = PIN["files"][GGUF_FILENAME]["artifactKey"]
ARTIFACT_SHA256 = PIN["files"][GGUF_FILENAME]["artifactSHA256"]
DOWNLOAD_URL = PIN["files"][GGUF_FILENAME]["url"]
# Cohere Transcribe 2 Nano supported ISO 639-1 language codes (D-1287).
SUPPORTED_LANGUAGES = frozenset({"ar", "de", "el", "en", "es", "fr", "it", "ja", "ko", "nl", "pl", "pt", "vi", "zh"})


def offers_style(selected):
    return selected == MODEL_ID


def show_style_upgrade(selected, pending, explicit):
    return offers_style(selected) and pending and explicit is None


def model_path(root=None):
    from .model_download import model_directory

    return model_directory(MODEL_ID, REVISION, root)


def local_override_path():
    """Optional local GGUF file or directory override for POC testing before dist publish."""
    raw = os.environ.get("ZIRMETO_COHERE_MODEL")
    if not raw:
        return None
    candidate = Path(raw)
    if candidate.is_dir():
        candidate = candidate / GGUF_FILENAME
    return candidate


def resolve_gguf_path(path_or_dir):
    target = Path(path_or_dir)
    if target.is_dir():
        return target / GGUF_FILENAME
    return target


def check_manifest(model):
    """Verify the dist manifest matches the pinned Cohere Nano Q4_K_M size and SHA-256."""
    actual = {
        f.path: (f.artifact.uncompressed_size, f.artifact.uncompressed_sha256, f.artifact.size) for f in model.files
    }
    if model.id != MODEL_ID or model.source_sha256 != REVISION or actual != FILES or len(model.files) != len(FILES):
        raise ValueError("Distribution manifest differs from the D-1287 Cohere Nano pin")
    for file in model.files:
        artifact = PIN["files"].get(file.path, {}).get("artifactSHA256")
        if artifact is not None and file.artifact.sha256 != artifact:
            raise ValueError("Compressed Cohere Nano artifact differs from the D-1287 pin")
    return model


def verify_model(path_or_dir, *, cancelled=None, verified_files=None):
    """Verify the pinned GGUF file without following symlinks and with TOCTOU fstat check."""
    gguf_path = resolve_gguf_path(path_or_dir)
    expected_size, expected_sha, _compressed = FILES[GGUF_FILENAME]
    with regular_input(gguf_path) as stream:
        before = os.fstat(stream.fileno())
        if before.st_size != expected_size:
            raise ValueError("Cohere Nano model size mismatch: " + GGUF_FILENAME)
        if not matches_sha256(stream, before, expected_sha, cancelled, verified_files=verified_files):
            raise ValueError("Cohere Nano model SHA256 mismatch: " + GGUF_FILENAME)
        return ((GGUF_FILENAME, before.st_ino, before.st_size, before.st_mtime_ns),)
