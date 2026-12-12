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
from .broker_lifecycle import BrokerIncompatible, check

LOG = logging.getLogger(__name__)
RECONNECT_S = (0.25, 0.5, 1, 2, 5)
PROFILE_CHECK_S = 5


class BrowserWatch:
    incompatible = None
    _failure = None

    def __init__(self, changed, *, path=None, profiles_changed=None, absent=None, incompatible=None):
        # changed(snapshot) for each pushed state, on the GTK thread; absent()
        # when the link is lost or no service answers (nothing records).
        # incompatible() after absent() when the service that listens speaks
        # another protocol (brokerStale): it is kept, never replaced (D-1406).
        self.changed, self.path = changed, path
        self.profiles_changed = profiles_changed
        self.absent = absent
        self.incompatible = incompatible
        # The last failure logged: a missing, refused or incompatible service
        # is logged once per change, not on every reconnect.
        self._failure = None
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
            error = None
            try:
                self._follow()
                failures = 0
            except Exception as failure:
                error = failure
                if not self.closed.is_set():
                    self._log_failure(error)
                failures += 1
            if self.closed.is_set():
                return
            GLib.idle_add(self._deliver_absent, isinstance(error, BrokerIncompatible))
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
            ready = browser_service.read_packet(stream)
            if not isinstance(ready, dict) or ready.get("ready") is not True:
                raise OSError("Application browser connection unavailable")
            # Any compatible service serves, whichever build or installation
            # started it (D-1406). Its identity is diagnostic only.
            check(ready.get("protocol"))
            self._answered()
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

    def _deliver_absent(self, incompatible=False):
        if not self.closed.is_set():
            self.snapshot = {}
            if self.absent is not None:
                self.absent()
            if incompatible and self.incompatible is not None:
                self.incompatible()
        return GLib.SOURCE_REMOVE

    def _log_failure(self, error):
        """One line per change of failure: reconnects must not flood the journal."""
        if isinstance(error, browser_service.BROKER_ABSENT):
            key = "absent"
        elif isinstance(error, BrokerIncompatible):
            key = ("incompatible", error.protocol)
        elif isinstance(error, TimeoutError):
            key = "timeout"
        else:
            key = type(error).__name__
        if key == self._failure:
            LOG.debug("Browser service link failed again: %s", error)
            return
        self._failure = key
        if key == "absent":
            LOG.info("No browser service is listening yet: %s", error)
        elif isinstance(error, BrokerIncompatible):
            LOG.warning("Browser service kept, but not used: %s", error)
        elif key == "timeout":
            # A slow or still-closing service (D-1281): retried, not a crash.
            LOG.warning("Browser service link timed out: %s", error)
        else:
            LOG.error("Browser service link failed", exc_info=error)

    def _answered(self):
        """A compatible service accepted the link: the next failure is news again."""
        if self._failure is not None:
            LOG.info("Browser service answers again")
            self._failure = None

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
