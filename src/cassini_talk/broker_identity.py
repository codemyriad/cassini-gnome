# SPDX-License-Identifier: GPL-3.0-or-later
"""Broker payload identity: frozen once per service, which alone checks its own installation."""

import hashlib
import os
import threading
import time
from pathlib import Path

from .installed_build import file_digest, read

_expected_cache = {}
_expected_lock = threading.Lock()


def _signature(path):
    """Stat key of one payload file; any rewrite, replace or truncation changes it."""
    info = os.lstat(path)
    return (str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def expected(root=None):
    """The payload identity, re-hashed only when a payload file's stat key changes.

    Browser polling asks for this every tick; hashing every installed file each
    time kept a worker busy on disk I/O and the GIL (D-1215).
    """
    root = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    manifest = root / "build-info.json"
    with _expected_lock:
        cached = _expected_cache.get(str(root))
    if manifest.exists():
        head = _signature(manifest)
        build = cached[2] if cached is not None and cached[0] == head else read(manifest)
        files = tuple(_signature(root / name) for name in build["files"])
        if cached is not None and cached[0] == head and cached[1] == files:
            return dict(cached[3])
        if not all(file_digest(root / name) == digest for name, digest in build["files"].items()):
            raise OSError("Application update is still being installed")
        version, identifier = build["version"], build["buildId"]
    else:
        # Source checkouts have no generated manifest. Include every runtime
        # module/catalog, never Git HEAD (several commits may share a payload).
        head, build = None, None
        paths = [
            path
            for path in sorted((root / "cassini_talk").rglob("*"))
            if path.suffix in (".py", ".json") and path.is_file()
        ]
        files = tuple(_signature(path) for path in paths)
        if cached is not None and cached[0] is None and cached[1] == files:
            return dict(cached[3])
        digest = hashlib.sha256()
        for path in paths:
            digest.update(str(path.relative_to(root)).encode() + b"\0" + path.read_bytes() + b"\0")
        version, identifier = "source", digest.hexdigest()
    result = dict(app="cassini-talk", version=version, buildId=identifier, moduleRoot=str(root.resolve()))
    with _expected_lock:
        _expected_cache[str(root)] = (head, files, build, result)
    return dict(result)


FLATPAK_IDS = {"io.codemyriad.CassiniTalk", "io.codemyriad.CassiniTalk.Devel"}


def installation_changed(loaded):
    """Whether this process's own installation now holds another build than `loaded` (D-1406).

    `loaded` is the identity frozen at startup (running()). Raises OSError
    while an update is still being installed. A Flatpak's /app stays the old
    deployment's mount, so it asks the host for the current one, as the app's
    own installed-build check does. Another installation has no bearing here.
    """
    if os.environ.get("FLATPAK_ID") in FLATPAK_IDS:
        from .installed_build import host_identity

        build, _location = host_identity()
    else:
        root = Path(loaded["moduleRoot"])
        if loaded["version"] != "source" and not (root / "build-info.json").exists():
            # A package manager replaces the manifest; a missing one is not a
            # source checkout, only an upgrade (or removal) in progress.
            raise OSError("Application update is still being installed")
        build = expected(root)
    return (build["version"], build["buildId"]) != (loaded["version"], loaded["buildId"])


def running():
    return dict(expected(), pid=os.getpid(), startedAt=time.time_ns() // 1_000_000)
