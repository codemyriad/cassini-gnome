# SPDX-License-Identifier: GPL-3.0-or-later
"""Broker payload identity; load only on a worker, freeze once per service."""

import hashlib
import os
import sys
import threading
import time
from concurrent.futures import Future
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


_host_targets = {}
_host_lock = threading.Lock()


def _key(local):
    return (os.environ.get("FLATPAK_ID"), *(local[key] for key in ("app", "version", "buildId", "moduleRoot")))


def remember_host_identity(build):
    """Publish a freshly verified installed deployment from BuildRefresh's worker."""
    if os.environ.get("FLATPAK_ID") not in {"io.codemyriad.CassiniTalk", "io.codemyriad.CassiniTalk.Devel"}:
        return
    local = expected()
    future = Future()
    future.set_result((build, None))
    with _host_lock:
        _host_targets[_key(local)] = future


def target(*, wait=True):
    local = expected()
    if os.environ.get("FLATPAK_ID") not in {"io.codemyriad.CassiniTalk", "io.codemyriad.CassiniTalk.Devel"}:
        return local
    key = _key(local)
    with _host_lock:
        future = _host_targets.get(key)
        if future is None:
            future = _host_targets[key] = Future()
            start = True
        else:
            start = False
    if start:

        def probe():
            from .installed_build import host_identity

            try:
                future.set_result(host_identity())
            except Exception as error:
                future.set_exception(error)

        threading.Thread(target=probe, name="cassini-host-identity", daemon=True).start()
    # Diagnostic lookup must never wait on GTK, including the first call.
    glib = sys.modules.get("gi.repository.GLib")
    if not future.done() and (not wait or glib is not None and glib.MainContext.default().is_owner()):
        return local
    try:
        discovered = future.result()
    except (OSError, ValueError):
        discovered = None
    with _host_lock:
        latest = _host_targets.get(key)
    if latest is not None and latest is not future:
        discovered = latest.result()  # A verified refresh superseded this in-flight probe.
    if discovered is not None:
        build, _location = discovered
        local.update(version=build["version"], buildId=build["buildId"])
    return local


def running():
    return dict(expected(), pid=os.getpid(), startedAt=time.time_ns() // 1_000_000)


def matches(identity, local=None):
    try:
        local = target(wait=False) if local is None else local
    except (OSError, ValueError):
        return False
    return isinstance(identity, dict) and all(identity.get(key) == value for key, value in local.items())
