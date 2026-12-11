# SPDX-License-Identifier: GPL-3.0-or-later
"""Application-scoped inventory and lifetime lease, independent of any window."""

import contextlib
import json
import logging
import select
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from gi.repository import GLib

from . import browser_service
from .broker_lifecycle import BrokerIncompatible, check

LOG = logging.getLogger(__name__)


class BrowserWatch:
    incompatible = None
    _failure = None

    def __init__(
        self,
        changed,
        *,
        path=None,
        profiles_changed=None,
        unanswered=None,
        absent=None,
        incompatible=None,
        interval_ms=500,
        clock=time.monotonic,
    ):
        # changed(snapshot, received_at) for each reply; absent(found_at) for a
        # poll that found no broker (BROKER_ABSENT: nothing records, an answer);
        # unanswered(failed_at) for any other failed poll (UNANSWERED: a broker
        # that is there but did not answer). incompatible(failed_at) for a
        # broker that speaks another protocol (brokerStale): it is kept, never
        # replaced (D-1406), and its poll is unanswered as well. Every stamp
        # is taken on the worker (broker_silent).
        self.changed, self.path = changed, path
        self.profiles_changed = profiles_changed
        self.unanswered = unanswered
        self.absent = absent
        self.incompatible = incompatible
        # The last failure logged: a missing, refused or incompatible broker
        # is logged once per change, not every poll.
        self._failure = None
        self.clock = clock
        self._profiles = self._delivered_profiles = None
        self._profile_checked = float("-inf")
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.lease = None
        self.active = True
        self.generation = time.monotonic_ns()
        self.future = None
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-brw-watch")
        self.timer = GLib.timeout_add(interval_ms, self.poll)
        self.poll()

    def _read(self):
        if self.profiles_changed and time.monotonic() - self._profile_checked >= 5:
            from .companion import profile_inventory

            self._profile_checked = time.monotonic()
            try:
                self._profiles = profile_inventory()
            except OSError:
                # Notify once; the app's bridge setup then owns backoff. It
                # suspends this watcher while host access is unavailable.
                self._profiles = "unavailable"
                LOG.debug("Could not inspect browser profiles", exc_info=True)
        target = self.path or browser_service.ensure_service(cancelled=self.closed, absent=self._found_absent)
        with self.lock:
            if self.lease is not None:
                poller = select.poll()
                poller.register(self.lease.fileno(), select.POLLRDHUP | select.POLLHUP | select.POLLERR)
                if poller.poll(0):
                    self.lease.close()
                    self.lease = None
            missing = self.lease is None
        if missing:
            lease = browser_service.connect(target, timeout=0.8)
            try:
                with lease.makefile("rwb") as stream:
                    with self.lock:
                        generation, active = self.generation, self.active
                    browser_service.send_packet(stream, dict(role="application", active=active, generation=generation))
                    ready = browser_service.read_packet(stream)
                    if not isinstance(ready, dict) or ready.get("ready") is not True:
                        raise OSError("Application browser connection unavailable")
                    check(ready.get("protocol"))
                lease.setblocking(False)
                with self.lock:
                    if self.closed.is_set():
                        lease.close()
                    else:
                        self.lease = lease
                        if generation != self.generation:
                            lease.sendall(
                                json.dumps(dict(active=self.active, generation=self.generation)).encode() + b"\n"
                            )
            except Exception:
                lease.close()
                raise
        if self.closed.is_set():
            return None
        with browser_service.connect(target, timeout=0.25) as connection, connection.makefile("rwb") as stream:
            browser_service.send_packet(stream, dict(role="app", action="status"))
            value = browser_service.read_packet(stream)
            if value is None or value.get("error"):
                raise OSError("Browser inventory unavailable")
            return value

    def _found_absent(self, _error):
        # On the worker: ensure_service found no broker and now spawns one,
        # waiting up to 5 s for it to take over. No broker is an answer now
        # (BROKER_ABSENT), so deliver it now, stamped as found, not after the
        # wait. Its generic failure, if the new broker never takes over, is
        # then a later unanswered poll that cannot revive the answer.
        at = self.clock()
        GLib.idle_add(self._deliver_absent, at)

    def _deliver_absent(self, at):
        if not self.closed.is_set() and self.absent is not None:
            self.absent(at)
        return GLib.SOURCE_REMOVE

    def _poll_once(self):
        try:
            value = self._read()
        except Exception as error:
            return self.clock(), None, error
        return self.clock(), value, None

    def poll(self):
        if self.closed.is_set():
            return GLib.SOURCE_REMOVE
        if self.future is None:
            self.future = self.executor.submit(self._poll_once)
            self.future.add_done_callback(lambda future: GLib.idle_add(self._received, future))
        return GLib.SOURCE_CONTINUE

    def _received(self, future):
        if not future.done():
            return False
        self.future = None
        if not self.closed.is_set():
            if self._profiles is not None and self._profiles != self._delivered_profiles:
                self._delivered_profiles = self._profiles
                self.profiles_changed()
            at, value, error = future.result()
            if error is not None:
                self._log_failure(error)
                if not isinstance(error, TimeoutError):
                    # A slow or still-closing broker (D-1281) keeps the lease:
                    # dropping it would end this app's attachment (and
                    # automatic recording) over one slow status reply (D-1440).
                    # The next poll still closes it if the broker hung up.
                    with self.lock:
                        if self.lease is not None:
                            self.lease.close()
                            self.lease = None
                if self.absent is not None and isinstance(error, browser_service.BROKER_ABSENT):
                    self.absent(at)
                else:
                    if self.incompatible is not None and isinstance(error, BrokerIncompatible):
                        self.incompatible(at)
                    if self.unanswered is not None:
                        self.unanswered(at)
            elif value is not None:
                if self._failure is not None:
                    LOG.info("Browser service answers again")
                    self._failure = None
                self.changed(value, at)
        return GLib.SOURCE_REMOVE

    def _log_failure(self, error):
        """One line per change of failure: a poll every 500 ms must not flood the journal."""
        if isinstance(error, browser_service.BROKER_ABSENT):
            key = "absent"
        elif isinstance(error, BrokerIncompatible):
            key = ("incompatible", error.protocol)
        elif isinstance(error, TimeoutError):
            key = "timeout"
        else:
            key = type(error).__name__
        if key == self._failure:
            LOG.debug("Browser inventory update failed again: %s", error)
            return
        self._failure = key
        if key == "absent":
            LOG.info("No browser service is listening yet: %s", error)
        elif isinstance(error, BrokerIncompatible):
            LOG.warning("Browser service kept, but not used: %s", error)
        elif key == "timeout":
            # A slow or still-closing broker (D-1281): retried, not a crash.
            LOG.warning("Browser inventory update timed out: %s", error)
        else:
            LOG.error("Browser inventory update failed", exc_info=error)

    def set_active(self, active):
        with self.lock:
            self.active = active
            self.generation = max(self.generation + 1, time.monotonic_ns())
            if self.lease is not None:
                try:
                    self.lease.sendall(json.dumps(dict(active=active, generation=self.generation)).encode() + b"\n")
                except OSError:
                    self.lease.close()
                    self.lease = None

    def pause(self):
        self.set_active(False)

    def resume(self):
        self.set_active(True)

    def close(self):
        self.closed.set()
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        with self.lock:
            if self.lease is not None:
                with contextlib.suppress(OSError):
                    self.lease.shutdown(2)
                self.lease.close()
                self.lease = None
        self.executor.shutdown(wait=False, cancel_futures=True)
