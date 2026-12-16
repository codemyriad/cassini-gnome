# SPDX-License-Identifier: GPL-3.0-or-later
"""App-side Stop/recovery orchestration for the shared S-12 publisher.

All entry points do IO and belong on a worker. This module owns no journal:
recovery, encoding and commit are delegated to library_v2. A capture's lease
must remain held from its first checkpoint through publication, so a second
process never finalizes its still-saving session.
"""

import logging
import os
import threading
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .export_audio import check_cancel
from .library_location import resolve_for_write
from .library_v2 import journal
from .library_v2.fsutil import fsync_dir

LOG = logging.getLogger(__name__)
_ENCODER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-lib-pub")
_PUBLISH_OBSERVERS_LOCK = threading.Lock()
_PUBLISH_OBSERVERS: list = []
_PUBLISH_FAILURE_OBSERVERS: list = []


def register_publish_observer(callback, *, failed=None):
    """Register read-only listeners notified when publish_stopped starts or fails."""
    with _PUBLISH_OBSERVERS_LOCK:
        if callback is not None and callback not in _PUBLISH_OBSERVERS:
            _PUBLISH_OBSERVERS.append(callback)
        if failed is not None and failed not in _PUBLISH_FAILURE_OBSERVERS:
            _PUBLISH_FAILURE_OBSERVERS.append(failed)


def unregister_publish_observer(callback, *, failed=None):
    with _PUBLISH_OBSERVERS_LOCK:
        if callback is not None and callback in _PUBLISH_OBSERVERS:
            _PUBLISH_OBSERVERS.remove(callback)
        if failed is not None and failed in _PUBLISH_FAILURE_OBSERVERS:
            _PUBLISH_FAILURE_OBSERVERS.remove(failed)


def _notify_publish_started(directory):
    with _PUBLISH_OBSERVERS_LOCK:
        observers = tuple(_PUBLISH_OBSERVERS)
    for callback in observers:
        try:
            callback(Path(directory))
        except Exception:
            LOG.exception("Publish observer failed; continuing audio publication")


def _notify_publish_failed(directory):
    with _PUBLISH_OBSERVERS_LOCK:
        observers = tuple(_PUBLISH_FAILURE_OBSERVERS)
    for callback in observers:
        try:
            callback(Path(directory))
        except Exception:
            LOG.exception("Publish failure observer failed")


def submit_stopped(session, *, cancel=None):
    """Bound encode concurrency across independent capture owners in a process."""
    if cancel is not None and cancel.is_set():
        future = Future()
        future.cancel()
        return future
    return _ENCODER.submit(publish_stopped, session, cancel=cancel)


def root_for(directory):
    """Recognise a hidden session without following links out of its Library."""
    directory = Path(directory).absolute()
    if journal.identity_of(directory) is None or directory.parent.name != "sessions":
        return None
    if directory.parent.parent.name != journal.META:
        return None
    if any(path.is_symlink() for path in (directory, directory.parent, directory.parent.parent)):
        raise ValueError("Unsafe Library session path")
    return directory.parent.parent.parent.resolve()


def capture_parent(root):
    """Create and sync the managed layout before the first capture checkpoint."""
    root = resolve_for_write(root)
    missing = []
    parent = root
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    for parent in reversed(missing):
        parent.mkdir(mode=0o700)
        fsync_dir(parent.parent)
    layout = journal.Layout(root)
    with journal.LibraryLock(layout):
        return layout.sessions


def publish_stopped(session, *, cancel=None):
    """Publish a stopped managed capture, keeping PCM on every failure.

    Explicit legacy/fixture parents are left alone. The producer calls this
    outside its PCM/transition locks after closing its writers and checkpointing
    the end event; it retains the capture lease until this function returns.
    """
    from .library_v2 import finalize

    if not session.finished:
        raise ValueError("Capture writers are still active")
    root = root_for(session.directory)
    if root is None:
        return None
    check_cancel(cancel)
    from .capture_report import record_capture

    record_capture(session.directory, session.manifest)
    check_cancel(cancel)
    _notify_publish_started(session.directory)
    try:
        return finalize.finalize(root, session.manifest["id"], cancel=cancel)
    except BaseException:
        _notify_publish_failed(session.directory)
        raise


@dataclass(frozen=True)
class RecoveryResult:
    directory: Path
    published: object = None
    error: Exception | None = None


def recover_completed(
    root, *, cancel=None, started=lambda _path: None, finished=lambda _path: None, skipped=lambda: None, excluded=()
):
    """Replay first, then publish idle stopped sessions one at a time (§11).

    A failed candidate is reported once and its WAVs are kept. Published-but-
    missing files, live captures and legacy root folders are never synthesized
    again. The caller may stop between results; no unbounded PCM is retained.
    """
    from . import meeting_store
    from .library_location import capture_lease
    from .library_v2 import finalize

    root = Path(root).resolve()
    layout = journal.Layout(root)
    if not layout.meta.exists():
        return
    if layout.meta.is_symlink() or layout.sessions.is_symlink():
        raise ValueError("Unsafe Library metadata path")
    check_cancel(cancel)
    report = journal.recover(root)
    for directory in report.published:
        check_cancel(cancel)
        yield RecoveryResult(directory, published=True)
    for directory in sorted(layout.sessions.iterdir()):
        check_cancel(cancel)
        identity = journal.identity_of(directory)
        if identity is None or identity[0] != "Recording" or directory.is_symlink() or not directory.is_dir():
            continue
        origin, identifier = identity
        if directory in excluded or report.blocks(origin, identifier):
            continue
        try:
            lease = capture_lease(identifier)
        except BlockingIOError:
            skipped()
            continue  # Includes saving, not just active PCM capture.
        began = False
        try:
            try:
                with meeting_store.LOCK:
                    metadata = meeting_store.read_metadata(directory)
                if metadata.get("published") is True:
                    continue  # File-only Write Down may recreate a cache without session.json.
                session = finalize.read_session(directory)
                from .session_events import read_events

                events = read_events(session.get("events"))
                explicitly_stopped = bool(events and events[-1]["type"] == "end")
                stopped = session.get("state") == "completed" or (
                    session.get("state") == "interrupted" and explicitly_stopped
                )
                if session.get("id") != identifier or not stopped:
                    continue
                check_cancel(cancel)
                started(directory)
                began = True
                from .capture_report import record_capture

                record_capture(directory, session)
                job = _ENCODER.submit(finalize.finalize, root, identifier, cancel=cancel)
                while True:
                    try:
                        result = job.result(timeout=0.25)
                        break
                    except TimeoutError:
                        if job.done():
                            result = job.result()  # Propagate an actual encoder timeout, not a wait timeout.
                            break
                        if cancel is not None and cancel.is_set():
                            job.cancel()  # A queued encode cannot hold Quit behind another session.
            except CancelledError:
                raise
            except (OSError, ValueError, RuntimeError) as error:
                yield RecoveryResult(directory, error=error)
            else:
                yield RecoveryResult(directory, published=result)
        finally:
            os.close(lease)
            if began:
                finished(directory)
