# SPDX-License-Identifier: GPL-3.0-or-later
"""Which meetings record or save, from the browser service's pushed state.

The app holds one persistent link to the service (BrowserWatch), which pushes
every change in order. There is one copy of the service's state, the app's
`_browser_snapshot`, so nothing here polls, ages or reconciles caches.
"""

from pathlib import Path

from .capture_guard import browser_capture_busy, browser_stopping
from .library import meeting_id


def browser_activity(snapshot):
    """({meeting id: "recording" | "saving"}, connected, {meeting id: path}) of one snapshot."""
    result, paths = {}, {}
    for status in (snapshot or {}).get("statuses", []):
        if not isinstance(status, dict) or not isinstance(status.get("path"), str):
            continue
        directory = Path(status["path"])
        identifier = meeting_id(directory) if directory.name.startswith("Recording-") else None
        if identifier and browser_capture_busy(status):
            result[identifier] = "saving" if status.get("stopping") else "recording"
            paths[identifier] = str(directory)
    connected = bool((snapshot or {}).get("connectedBrowsers", (snapshot or {}).get("browsers")))
    return result, connected, paths


def read_browser_activity(path=None, with_connection=False, with_paths=False):
    """One status request (a Library move checks this once). No service reads as idle."""
    from .browser_wire import request

    try:
        value = request("status", path=path)
    except (OSError, ValueError):
        value = {}
    result, connected, paths = browser_activity(value)
    if with_paths:
        return result, connected, paths
    return (result, connected) if with_connection else result


def recorder_activity(windows):
    result = {}
    from .capture_guard import native_recorders, recorder_stopping

    recorders = {id(recorder): recorder for target in windows for recorder in native_recorders(target)}
    for recorder in recorders.values():
        stopping = recorder_stopping(recorder)
        if recorder.pipeline is None and not stopping:
            continue
        # The current standalone Opus recorder has no Library UUID. Do not
        # invent one from its timestamp or title. Recognise controller-owned
        # session directories when present, including the future native route.
        session = getattr(recorder, "session", None)
        directory = getattr(session, "directory", None)
        if directory is None and getattr(recorder, "path", None):
            directory = Path(recorder.path).parent
        identifier = meeting_id(Path(directory)) if directory else None
        if identifier:
            result[identifier] = "saving" if stopping else "recording"
    return result


def application_activity(app, browser=None, fallback=()):
    """One controller projection for both immediate and periodic Library refresh."""
    browser_stops = browser_stopping(app)
    stop_all_browser = None in browser_stops
    stopping_ids = {
        identifier for entry in browser_stops if isinstance(entry, str) and (identifier := meeting_id(Path(entry)))
    }

    def stopping(identifier, state):
        return "saving" if state == "recording" and (stop_all_browser or identifier in stopping_ids) else state

    activity = {}
    # A window's BrowserActivity mirrors the app's snapshot; a window without one shows its fixture.
    shown = dict(fallback) if browser is None else browser.snapshot
    activity.update({identifier: stopping(identifier, state) for identifier, state in shown.items()})
    activity.update(recorder_activity(app.get_windows() + [app]))
    if recovery := getattr(app, "library_recovery", None):
        activity.update(recovery.activity)
    states, _, _ = browser_activity(getattr(app, "_browser_snapshot", {}))
    activity.update({identifier: stopping(identifier, state) for identifier, state in states.items()})
    for identifier in stopping_ids:
        activity[identifier] = "saving"
    return activity


class BrowserActivity:
    """A Library window's view of the app's pushed browser state."""

    def __init__(self, changed, *, snapshot=None, path=None):
        self.changed = changed
        self.path = path
        self.snapshot, self.connected, self.paths = browser_activity(snapshot)

    def update(self, snapshot):
        value = browser_activity(snapshot)
        if value != (self.snapshot, self.connected, self.paths):
            self.snapshot, self.connected, self.paths = value
            self.changed()

    def close(self):
        self.changed = lambda: None
