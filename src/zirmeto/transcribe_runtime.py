# SPDX-License-Identifier: GPL-3.0-or-later
"""Private transcribe.cpp (ggml) runtime locator; never load native libraries on GTK."""

import hashlib
import json
import os
import sys
from pathlib import Path

from .received import regular_input

TRANSCRIBE_CPP_VERSION = "0.6.0"
TRANSCRIBE_CPP_COMMIT = "fcdf11ce393741db1bf7a84c9d3b6d74c6684866"
LIBRARY_NAME = "libtranscribe.so"


def runtime_path():
    """Directory containing libtranscribe.so (and companion libggml*.so if shared)."""
    if os.environ.get("ZIRMETO_TRANSCRIBE_LIB"):
        return Path(os.environ["ZIRMETO_TRANSCRIBE_LIB"]).resolve().parent
    if os.environ.get("ZIRMETO_TRANSCRIBE_BUNDLE"):
        return Path(os.environ["ZIRMETO_TRANSCRIBE_BUNDLE"])
    try:
        value = json.loads(Path(__file__).with_name("paths.json").read_text()).get("transcribe")
    except (OSError, ValueError):
        value = None
    return Path(value) if value else Path(__file__).resolve().parents[2] / "transcribe/bundle"


def library_path(runtime=None):
    """Exact path to libtranscribe.so."""
    if runtime is None and os.environ.get("ZIRMETO_TRANSCRIBE_LIB"):
        return Path(os.environ["ZIRMETO_TRANSCRIBE_LIB"])
    base = Path(runtime) if runtime is not None else runtime_path()
    if base.is_file():
        return base
    return base / LIBRARY_NAME


def available(runtime=None):
    """Cheap, import-free check for GTK whether libtranscribe.so is installed."""
    return sys.platform == "linux" and library_path(runtime).is_file()


def runtime_identity(runtime=None):
    """Deterministic SHA-256 identity of the loaded libtranscribe.so for recognition cache."""
    lib = library_path(runtime)
    try:
        # CMake installs libtranscribe.so as a link to the versioned binary.
        # Hash that target even when a patch keeps the same ABI and upstream pin.
        with regular_input(lib.resolve(strict=True)) as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except (OSError, ValueError):
        return f"transcribe.cpp-{TRANSCRIBE_CPP_VERSION}-{TRANSCRIBE_CPP_COMMIT[:12]}"
