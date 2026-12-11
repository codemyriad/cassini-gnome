# SPDX-License-Identifier: GPL-3.0-or-later
"""The app's one persistent link to the browser service.

It says whether this app lets automatic recording run (active, generation) and
receives the service's state as pushed diffs: no status polling. A lost link is
reported at once (absent) and reconnected with a short backoff.
"""

import contextlib
import json
import logging
import threading
import time

from gi.repository import GLib

from . import browser_service

LOG = logging.getLogger(__name__)
RECONNECT_S = (0.25, 0.5, 1, 2, 5)
PROFILE_CHECK_S = 5


class BrowserWatch:
    def __init__(self, changed, *, path=None, profiles_changed=None, absent=None):
        # changed(snapshot) for each pushed state, on the GTK thread; absent()
        # when the link is lost or no service answers (nothing records).
        self.changed, self.path = changed, path
        self.profiles_changed = profiles_changed
        self.absent = absent
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.connection = None
        self.active = True
        self.generation = time.monotonic_ns()
        self.snapshot = {}
        self._profiles = None
        if profiles_changed is not None:
            # Browser profiles are files, not service state: a slow local check, off the GTK thread.
            threading.Thread(target=self._watch_profiles, daemon=True, name="ct-brw-prof").start()
        self.thread = threading.Thread(target=self._run, daemon=True, name="ct-brw-watch")
        self.thread.start()

    def _watch_profiles(self):
        from .companion import profile_inventory

        while not self.closed.is_set():
            try:
                profiles = profile_inventory()
            except OSError:
                profiles = "unavailable"
                LOG.debug("Could not inspect browser profiles", exc_info=True)
            if profiles != self._profiles:
                self._profiles = profiles
                GLib.idle_add(self._deliver_profiles)
            self.closed.wait(PROFILE_CHECK_S)

    def _deliver_profiles(self):
        if not self.closed.is_set():
            self.profiles_changed()
        return GLib.SOURCE_REMOVE

    def _run(self):
        failures = 0
        while not self.closed.is_set():
            try:
                self._follow()
                failures = 0
            except Exception as error:
                if not self.closed.is_set():
                    LOG.info("Browser service link lost: %s", error)
                failures += 1
            if self.closed.is_set():
                return
            GLib.idle_add(self._deliver_absent)
            self.closed.wait(RECONNECT_S[min(failures, len(RECONNECT_S) - 1)])

    def _follow(self):
        target = self.path or browser_service.ensure_service(cancelled=self.closed)
        connection = browser_service.connect(target, timeout=5)
        with connection, connection.makefile("rwb") as stream:
            with self.lock:
                if self.closed.is_set():
                    return
                self.connection = connection
                generation, active = self.generation, self.active
            browser_service.send_packet(stream, dict(role="application", active=active, generation=generation))
            if browser_service.read_packet(stream) != dict(ready=True, protocol=2):
                raise OSError("Application browser connection unavailable")
            with self.lock:
                changed = generation != self.generation
            if changed:
                self._send_state()
            connection.settimeout(None)  # Pushes come when something changes.
            snapshot = {}
            while (packet := browser_service.read_packet(stream)) is not None:
                if packet.get("type") == "state" and isinstance(packet.get("changed"), dict):
                    snapshot = dict(snapshot, **packet["changed"])
                    GLib.idle_add(self._deliver, snapshot)
        with self.lock:
            self.connection = None

    def _deliver(self, snapshot):
        if not self.closed.is_set():
            self.snapshot = snapshot
            self.changed(snapshot)
        return GLib.SOURCE_REMOVE

    def _deliver_absent(self):
        if not self.closed.is_set():
            self.snapshot = {}
            if self.absent is not None:
                self.absent()
        return GLib.SOURCE_REMOVE

    def _send_state(self):
        """Tell the service the latest state (off the GTK thread; the service ignores an older generation)."""
        with self.lock:
            connection, state = self.connection, dict(active=self.active, generation=self.generation)
        if connection is not None:
            try:
                connection.sendall(json.dumps(state).encode() + b"\n")
            except OSError:
                with contextlib.suppress(OSError):
                    connection.shutdown(2)

    def set_active(self, active):
        with self.lock:
            self.active = active
            self.generation = max(self.generation + 1, time.monotonic_ns())
        threading.Thread(target=self._send_state, daemon=True, name="ct-brw-state").start()

    def pause(self):
        self.set_active(False)

    def resume(self):
        self.set_active(True)

    def close(self):
        self.closed.set()
        with self.lock:
            if self.connection is not None:
                with contextlib.suppress(OSError):
                    self.connection.shutdown(2)
