# SPDX-License-Identifier: GPL-3.0-or-later
"""Locate the private inference bundle without loading native libraries in GTK."""

import hashlib
import json
import os
import sys
from pathlib import Path

from .file_checks import regular_input

TRANSCRIBE_CPP_VERSION = "0.6.0"
TRANSCRIBE_CPP_COMMIT = "fcdf11ce393741db1bf7a84c9d3b6d74c6684866"
LIBRARY_NAME = "libtranscribe.so"
INFERENCE_LIBRARY_NAME = "libzirmeto_inference.so"


def runtime_path():
    """Return the private bundle or an explicitly requested library file."""
    if os.environ.get("ZIRMETO_TRANSCRIBE_LIB"):
        # Preserve the exact entry point when passing it to the worker.
        return Path(os.environ["ZIRMETO_TRANSCRIBE_LIB"]).absolute()
    if os.environ.get("ZIRMETO_TRANSCRIBE_BUNDLE"):
        return Path(os.environ["ZIRMETO_TRANSCRIBE_BUNDLE"])
    try:
        value = json.loads(Path(__file__).with_name("paths.json").read_text()).get("transcribe")
    except (OSError, ValueError):
        value = None
    return Path(value) if value else Path(__file__).resolve().parents[2] / "transcribe/bundle"


def library_path(runtime=None):
    """Prefer zirmeto-inference. Older developer bundles only contain libtranscribe."""
    base = Path(runtime) if runtime is not None else runtime_path()
    if base.is_file():
        return base
    shared = base / INFERENCE_LIBRARY_NAME
    if shared.is_file() or shared.is_symlink():
        return shared
    return base / LIBRARY_NAME


def is_inference_library(path):
    return path.name == INFERENCE_LIBRARY_NAME or path.name.startswith(INFERENCE_LIBRARY_NAME + ".")


def available(runtime=None):
    """Check that the entry point and its transcribe.cpp backend exist."""
    lib = library_path(runtime)
    return (
        sys.platform == "linux"
        and lib.is_file()
        and (not is_inference_library(lib) or lib.with_name(LIBRARY_NAME).is_file())
    )


def runtime_identity(runtime=None):
    """Hash the entry point, transcribe.cpp and CPU kernels used for raw recognition."""
    lib = library_path(runtime)
    try:
        backend = lib.with_name(LIBRARY_NAME) if is_inference_library(lib) else lib
        backend = backend.resolve(strict=True)
        with regular_input(backend) as stream:
            digest = hashlib.file_digest(stream, "sha256")
        # CMake may provide several symlinks to the same versioned library.
        # Keep a linked, single-file runtime's original digest.
        companions = {p.resolve(strict=True) for p in backend.parent.glob("libggml*.so*") if p.is_file()}
        if is_inference_library(lib):
            companions.add(lib.resolve(strict=True))
        for path in sorted(companions):
            with regular_input(path) as stream:
                digest.update(os.fsencode(path.name) + b"\0")
                digest.update(hashlib.file_digest(stream, "sha256").digest())
        return digest.hexdigest()
    except (OSError, ValueError):
        return f"transcribe.cpp-{TRANSCRIBE_CPP_VERSION}-{TRANSCRIBE_CPP_COMMIT[:12]}"
