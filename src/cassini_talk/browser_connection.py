# SPDX-License-Identifier: GPL-3.0-or-later
"""D31 quiet single-flight setup, shared retry policy for native and Flatpak."""

import errno
import json
import logging
import os
import random
import threading
from concurrent.futures import Future

from . import companion
from .strings import text

LOG = logging.getLogger(__name__)


def state_text(state):
    if state is None:
        return text("settings.browser.status.notSetUp")
    if state["phase"] == "connected":
        return (
            text("browser.state.connected", browser=", ".join(state["names"]))
            if state["names"]
            else text("browser.state.connectedGeneric")
        )
    if state["phase"] == "failed":
        return text("browser.state.failed", reason=text("browser.state.reason." + state["reason"]))
    if state["phase"] == "brokerStale":
        # The service runs, but speaks another protocol (D-1406): it is not
        # available to this app until it ends itself.
        return text("browser.state.failed", reason=text("browser.state.reason.temporary"))
    return text("browser.state." + state["phase"])


def add_text(state):
    from .companion_bundle import store_listing_public

    if not store_listing_public():
        return text("companion.local.add")
    browser = state.get("browser") if state else None
    return text("browser.state.add", browser=browser.name) if browser else text("browser.state.addGeneric")


class Backoff:
    def __init__(self, jitter=random.uniform):
        self.jitter = jitter
        self.reset()

    def reset(self):
        self.base = 5

    def next(self):
        delay = min(300, self.base * (1 + self.jitter(-0.2, 0.2)))
        self.base = min(300, self.base * 2)
        return delay


def setup(*, force=False):
    ready, retryable = companion.probe()
    if not ready:
        raise companion.SetupError("temporary" if retryable else "unsafe", retryable=retryable, available=False)
    from .companion_bundle import prepare

    try:
        prepare()
    except (OSError, ValueError):
        # Folder preparation cannot invalidate an existing store connection.
        # An explicit Add from Cassini retries it and shows its own true error.
        LOG.warning("Could not prepare the local browser companion", exc_info=True)
    browsers = companion.installed_browsers()
    if not browsers:
        raise companion.SetupError("noBrowser")
    try:
        from .registration import health

        if force:
            companion.register(browsers=browsers, force=True)
        else:
            companion.register(browsers=browsers)
        if health(browsers):
            raise companion.SetupError("buildMissing", retryable=True)
    except OSError as error:
        from .registration import dead_registration

        try:
            dead = dead_registration(browsers)
        except OSError:
            dead = False
        if dead:
            original = error
            error = companion.SetupError("buildMissing", retryable=True)
            error.__cause__ = original
        error.browsers = tuple(browsers)
        raise error
    return tuple(browsers)


def classify(error):
    if isinstance(error, companion.SetupError):
        return error
    if isinstance(error, OSError):
        if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            return companion.SetupError("unwritable")
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            return companion.SetupError("unsafe")
    return companion.SetupError("temporary", retryable=True)


class BrowserConnection:
    def __init__(
        self,
        changed,
        *,
        available=True,
        attempt=setup,
        later=None,
        post=None,
        cancel=None,
        jitter=random.uniform,
        ever_connected=False,
        health_check=None,
    ):
        if later is None:
            from gi.repository import GLib

            def later(seconds, callback):
                return GLib.timeout_add(max(1, round(seconds * 1000)), callback, priority=GLib.PRIORITY_LOW)

            def post(callback, *args):
                return GLib.idle_add(callback, *args, priority=GLib.PRIORITY_LOW)

            cancel = GLib.source_remove
        self.changed, self.attempt = changed, attempt
        if health_check is None:
            from .registration import health

            health_check = health
        self.health_check = health_check
        self.health_future = None
        self.force = False
        self.later, self.post, self.cancel = later, post, cancel
        self.backoff = Backoff(jitter)
        self.available = available
        self.closed = self.succeeded = self.connected = False
        self.ever_connected = bool(ever_connected)
        self.error = None
        # D58 point 5: a companion speaks a newer control version than this app.
        self.app_too_old = False
        # D-1406: the running browser service speaks another protocol.
        self.broker_stale = False
        self.browsers = self.names = ()
        self.future = None
        self.timer = 0
        self.revision = 0
        self.peers = ()
        self.bundled_version = None

    def snapshot(self):
        phase = (
            "connected"
            if self.connected
            else "settingUp"
            if self.future is not None
            else "needsBrowser"
            if self.error and self.error.reason == "noBrowser"
            else "failed"
            if self.error
            # A real setup failure keeps its Retry; brokerStale and appTooOld come after it.
            else "brokerStale"
            if self.broker_stale
            else "appTooOld"
            if self.app_too_old
            else "waiting"
            if self.succeeded
            else "settingUp"
        )
        browser = self.browsers[0] if self.browsers else None
        return dict(
            phase=phase,
            names=self.names,
            browser=browser,
            reason=self.error.reason if self.error else None,
            everConnected=self.ever_connected,
            peers=self.peers,
            bundledVersion=self.bundled_version,
        )

    def observe(self, snapshot):
        if self.closed:
            return
        from .browser_health import read_peers

        before = self.connected, self.names, self.app_too_old, self.peers, self.broker_stale
        self.broker_stale = False  # A compatible service answered.
        self.peers = read_peers(snapshot.get("browserPeers"))
        self.connected = bool(snapshot.get("connectedBrowsers", snapshot.get("browsers")))
        self.ever_connected |= self.connected
        self.names = tuple(snapshot.get("browserNames", []))
        self.app_too_old = bool(snapshot.get("appTooOld")) and not self.connected
        if before != (self.connected, self.names, self.app_too_old, self.peers, self.broker_stale):
            self.changed()
        if not self.connected and self.succeeded and self.browsers and not self.future and not self.timer:
            self._check_health()

    def mark_broker_stale(self):
        if self.closed or self.broker_stale:
            return
        self.broker_stale = True
        self.connected = False
        self.changed()

    def _check_health(self):
        if self.health_future is not None or self.closed:
            return
        future = self.health_future = Future()
        future.add_done_callback(lambda result: self.post(self._health_finished, result))
        browsers = self.browsers

        def work():
            try:
                future.set_result(self.health_check(browsers))
            except Exception as error:
                future.set_exception(error)

        threading.Thread(target=work, name="ct-reg-health", daemon=True).start()

    def _health_finished(self, future):
        self.health_future = None
        if self.closed or self.connected or self.future is not None:
            return False
        try:
            repair = future.result()
        except Exception as error:
            self.error = classify(error)
            if not self.timer:
                self.timer = self.later(self.backoff.next(), self._start)
            self.changed()
        else:
            if repair:
                self.trigger()
        return False

    def trigger(self, *, force=False):
        if self.closed:
            return
        self.force |= force
        self.revision += 1
        self.backoff.reset()
        if self.timer:
            self.cancel(self.timer)
            self.timer = 0
        if self.future is None:
            self._start()

    def _start(self):
        if self.closed:
            return False
        self.timer = 0
        self.error = None
        force, self.force = self.force, False
        future, revision = Future(), self.revision
        self.future = future
        future.add_done_callback(lambda f: self.post(self._finished, f, revision))

        def work():
            if not future.set_running_or_notify_cancel():
                return
            try:
                # Linux task priority applies to this worker, never GTK.
                tid = threading.get_native_id()
                os.setpriority(os.PRIO_PROCESS, tid, max(10, os.getpriority(os.PRIO_PROCESS, tid)))
                from .companion_bundle import bundle_directory

                try:
                    manifest = bundle_directory() / "manifest.json"
                    self.bundled_version = json.loads(manifest.read_text())["version"]
                except (OSError, ValueError, KeyError):
                    self.bundled_version = None
                result = self.attempt(force=True) if force else self.attempt()
            except Exception as error:
                future.set_exception(error)
            else:
                future.set_result(result)

        # Quit must not wait for an external host command's timeout.
        threading.Thread(target=work, name="ct-brw-setup", daemon=True).start()
        self.changed()
        return False

    def _finished(self, future, revision):
        if not future.done():
            return False
        self.future = None
        if self.closed:
            return False
        if revision != self.revision:
            self._start()  # A trigger during IO coalesces into one fresh check.
            return False
        try:
            self.browsers = future.result()
        except Exception as error:
            self.error = classify(error)
            if self.error.reason == "noBrowser":
                LOG.info("No supported browser is installed")
            else:
                LOG.warning("Background browser setup failed: %s", error)
            self.browsers = getattr(error, "browsers", self.browsers)
            if self.error.reason == "noBrowser":
                self.browsers = ()
            self.available = self.error.available
            if self.error.retryable:
                self.timer = self.later(self.backoff.next(), self._start)
        else:
            self.available = self.succeeded = True
            self.backoff.reset()
        self.changed()
        return False

    def close(self):
        self.closed = True
        if self.timer:
            self.cancel(self.timer)
            self.timer = 0
        if self.future:
            self.future.cancel()
