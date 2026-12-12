# SPDX-License-Identifier: GPL-3.0-or-later
"""Content-free history of browser call and recording transitions (D-1441 decision 6).

It answers "why did this recording start, not start, or stop?" for diagnostics.
Each entry holds only a timestamp, an event name, a reason code, a tab alias
(1, 2, ... in order of first appearance in this service run, never a tab id) and
the recording's opaque Library id: never titles, URLs, participant names, paths
or audio. Entries older than RETENTION are dropped, at most CAP are kept, and a
recording's entries go when the user deletes or discards it (forget()).

The service appends; the app may forget. Both take an advisory lock on the file.
"""

import contextlib
import fcntl
import json
import logging
import os
import threading
import time
from pathlib import Path

LOG = logging.getLogger(__name__)
RETENTION_MS = 7 * 24 * 3600 * 1000
CAP = 20000
EVENTS = frozenset(
    (
        "hooked",
        "hookUnavailable",
        "callStarted",
        "callEnded",
        "recordingStarted",
        "recordingStopped",
        "held",
        "continued",
        "discarded",
        "fallbackStarted",
        "startFailed",
        "suppressed",
        "resumeAsked",
    )
)
_FIELDS = ("at", "event", "reason", "route", "tab", "recording", "automatic")


def history_path():
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return state / "cassini" / "call-history.jsonl"


@contextlib.contextmanager
def _locked(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def _read(path):
    entries = []
    with contextlib.suppress(FileNotFoundError):
        for line in path.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                value = json.loads(line)
                if isinstance(value, dict) and value.get("event") in EVENTS and type(value.get("at")) is int:
                    entries.append(value)
    return entries


def _write(path, entries):
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "w", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        for entry in entries:
            stream.write(json.dumps(entry, separators=(",", ":")) + "\n")
    os.replace(temporary, path)


def _kept(entries, now_ms):
    return [e for e in entries if now_ms - RETENTION_MS <= e["at"]][-CAP:]


def read(path=None, *, recording=None, now_ms=None):
    """Entries kept now, oldest first; only one recording's with `recording`."""
    path = Path(path or history_path())
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    try:
        with _locked(path):
            entries = _kept(_read(path), now_ms)
    except OSError:
        return []
    return [e for e in entries if recording is None or e.get("recording") == recording]


def forget(recording, path=None):
    """Purge a deleted or discarded recording's entries."""
    if not isinstance(recording, str) or not recording:
        return
    path = Path(path or history_path())
    try:
        with _locked(path):
            entries = _read(path)
            kept = [e for e in entries if e.get("recording") != recording]
            if len(kept) != len(entries):
                _write(path, kept)
    except OSError as error:
        LOG.warning("Could not purge a recording's call history: %s", error)


class CallHistory:
    """The service's writer: appends, and compacts once the file outgrows its bounds."""

    def __init__(self, path=None, *, wall=time.time):
        self.path = Path(path or history_path())
        self.wall = wall
        self.lock = threading.Lock()
        self.aliases = {}
        self.appended = 0

    def alias(self, key):
        """1, 2, ... for each tab key in order of first appearance; None for none."""
        if key is None:
            return None
        with self.lock:
            return self.aliases.setdefault(key, len(self.aliases) + 1)

    def record(self, event, *, reason=None, route=None, tab=None, recording=None, automatic=None):
        if event not in EVENTS:
            raise ValueError(event)
        entry = dict(at=int(self.wall() * 1000), event=event)
        for name, value in (
            ("reason", reason),
            ("route", route),
            ("tab", self.alias(tab)),
            ("recording", recording),
            ("automatic", automatic),
        ):
            if value is not None:
                entry[name] = value
        LOG.info("Call transition: %s", " ".join(f"{k}={entry[k]}" for k in _FIELDS if k in entry))
        try:
            with self.lock, _locked(self.path):
                with open(self.path, "a", encoding="utf-8") as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write(json.dumps(entry, separators=(",", ":")) + "\n")
                self.appended += 1
                if self.appended % 500 == 1:
                    entries = _read(self.path)
                    kept = _kept(entries, entry["at"])
                    if len(kept) != len(entries):
                        _write(self.path, kept)
        except OSError as error:
            LOG.warning("Could not record a call transition: %s", error)
        return entry
