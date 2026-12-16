# SPDX-License-Identifier: GPL-3.0-or-later
"""One companion control link: its inventory, its commands, and its writer.

The companion pushes everything (SPEC-CONTROL calls-v2): `meetings` snapshots,
`callStarted`/`callEnded` events, `status` and command `result`s. This module
only validates and keeps what it says; browser_service.py decides what to do.
"""

import contextlib
import itertools
import logging
import socket
import threading
from collections import deque
from uuid import uuid4

from . import browser_health
from .browser_wire import encode_packet

LOG = logging.getLogger(__name__)
CALLS_V2 = "calls-v2"
# The popup's "Record the whole tab" as an independent service capture (SPEC-CONTROL
# "Whole-tab service capture", D-1417): live level and The others spectrogram.
WHOLE_TAB = "whole-tab-service-v1"
SENDER_ME = "sender-me-v1"
MAX_TAB = 9007199254740991
# A peer that stops reading must not hold the writer or the commands behind it.
OUTBOUND_LIMIT = 64
UNANSWERED_LIMIT = 64  # a browser that never answers its Starts does not grow this without bound
HOOK_STATES = ("ready", "pending", "unavailable")


def _tab(value):
    return value if type(value) is int and 0 <= value <= MAX_TAB else None


def _token(value, limit=200):
    return value if isinstance(value, str) and 0 < len(value.encode("utf-8")) <= limit else None


def meeting_rows(packet):
    """{tabId: row} from a `meetings` snapshot; malformed rows are skipped."""
    values = packet.get("meetings")
    if not isinstance(values, list) or len(values) > 100:
        raise ValueError("Invalid meeting inventory")
    rows = {}
    for value in values:
        if not isinstance(value, dict) or (tab := _tab(value.get("tabId"))) is None:
            continue
        url, title, count = value.get("url"), value.get("title"), value.get("sourceCount")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")) or not isinstance(title, str):
            continue
        row = dict(
            tabId=tab,
            title=title[:200],
            url=url[:2048],
            sourceCount=count if type(count) is int and 0 <= count <= 4096 else 0,
            hook=value.get("hook") if value.get("hook") in HOOK_STATES else "pending",
        )
        if (call := _token(value.get("callId"))) is not None:
            row["callId"] = call
        if isinstance(value.get("service"), str) and 0 < len(value["service"]) <= 80:
            row["service"] = value["service"]
        row["heard"] = "callId" in row
        rows[tab] = row
    return rows


def session_rows(packet):
    """{tabId: session} of the companion's own recordings, from a `status`."""
    items = packet.get("sessions")
    if items is None:
        tab = _tab(packet.get("tabId"))
        items = [packet] if tab is not None and packet.get("recording") is True else []
    if not isinstance(items, list) or len(items) > 100:
        raise ValueError("Invalid recording inventory")
    sessions = {}
    for item in items:
        if not isinstance(item, dict) or (tab := _tab(item.get("tabId"))) is None or item.get("recording") is not True:
            continue
        sessions[tab] = {
            key: item[key] for key in ("tabId", "captureId", "path", "stopping", "mode", "message") if key in item
        }
    return sessions


class Pending:
    def __init__(self, action, tab):
        self.action, self.tab = action, tab
        self.event = threading.Event()
        self.result = None


class BrowserPeer:
    def __init__(self, stream, connection, browser_name=None, browser_instance=None):
        self.id = str(uuid4())
        self.stream, self.connection = stream, connection
        self.browser_name = browser_name if isinstance(browser_name, str) and len(browser_name) <= 100 else None
        self.browser_instance = _token(browser_instance, 128)
        self.capabilities = frozenset()
        self.hello_seen = self.status_seen = False
        self.calls_v2 = self.whole_tab = False
        self.diagnostics = {}
        self.health = None
        self.rows = {}
        self.sessions = {}
        self.pending = {}
        # requestId -> tab of the Starts this side stopped waiting for (timed out
        # or abandoned) that the browser has not answered: it may still hold them.
        self.unanswered = {}
        self.error = None
        self.closed = False
        self._serial = itertools.count(1)
        self._outbound = deque()
        self._ready = threading.Condition()
        self._writer = None

    @property
    def scope(self):
        """Names this browser's tabs across control reconnects of one browser process."""
        return self.browser_instance or self.id

    def key(self, tab):
        return (self.scope, tab)

    # -- inbound -------------------------------------------------------------

    def hello(self, packet):
        version = packet.get("version")
        if type(version) is not int or version != 1:
            raise ValueError(f"Unsupported browser control version {str(version)[:32]}")
        self.hello_seen = True
        self.diagnostics = browser_health.diagnostics(self.diagnostics, packet)
        values = packet.get("capabilities", [])
        self.capabilities = frozenset(
            c for c in (values if isinstance(values, list) and len(values) <= 16 else ()) if isinstance(c, str)
        )
        self.calls_v2 = self.whole_tab = False
        # Only what hello offered: an older companion ignores a configure naming
        # a capability it does not know, calls-v2 with it.
        offered = [c for c in (CALLS_V2, WHOLE_TAB) if c in self.capabilities]
        if offered:
            self.send(dict(type="configure", capabilities=offered))

    def configured(self, packet):
        values = packet.get("capabilities")
        valid = isinstance(values, list) and all(isinstance(value, str) for value in values)
        valid = valid and len(set(values)) == len(values) <= 2 and set(values) <= {CALLS_V2, WHOLE_TAB}
        self.calls_v2 = valid and CALLS_V2 in values
        self.whole_tab = valid and WHOLE_TAB in values

    def status(self, packet):
        if type(packet.get("recording")) is not bool:
            return
        self.status_seen = True
        self.diagnostics = browser_health.diagnostics(self.diagnostics, packet.get("browserHealth"))
        self.health = browser_health.health(packet.get("browserHealth"))
        self.sessions = session_rows(packet)

    def result(self, packet):
        self.unanswered.pop(packet.get("requestId"), None)
        pending = self.pending.get(packet.get("requestId"))
        if pending is not None:
            pending.result = packet
            pending.event.set()

    # -- outbound ------------------------------------------------------------

    def request_id(self):
        return f"zirmeto-{next(self._serial)}-{uuid4().hex[:8]}"

    def command(self, action, tab, *, timeout, request_id=None, **fields):
        """Send a command and wait for its result: None if the link closed or it timed out."""
        request = request_id or self.request_id()
        pending = self.pending[request] = Pending(action, tab)
        try:
            self.send(dict(type="command", requestId=request, action=action, tabId=tab, **fields))
            pending.event.wait(timeout)
            return pending.result
        finally:
            self.pending.pop(request, None)
            if action == "start" and pending.result is None and not self.closed:
                self.unanswered[request] = tab
                while len(self.unanswered) > UNANSWERED_LIMIT:
                    del self.unanswered[next(iter(self.unanswered))]

    def abandon(self, request_id):
        """Stop waiting for a command's result: its command() returns None now."""
        pending = self.pending.get(request_id)
        if pending is not None:
            pending.event.set()

    def starts_in_flight(self, tab):
        """The requestIds of the Starts the browser may still be carrying out
        in tab: awaited here, or no longer awaited but never answered."""
        waiting = {r for r, p in list(self.pending.items()) if p.action == "start" and p.tab == tab}
        return waiting | {r for r, t in list(self.unanswered.items()) if t == tab}

    def busy_tabs(self):
        return sorted({p.tab for p in list(self.pending.values())} | set(self.sessions))

    def send(self, packet):
        data = encode_packet(packet)
        with self._ready:
            if self.closed:
                raise OSError("The browser connection is closed")
            if len(self._outbound) >= OUTBOUND_LIMIT:
                self.close()
                raise OSError("The browser stopped reading commands")
            self._outbound.append(data)
            if self._writer is None:
                self._writer = threading.Thread(target=self._write, daemon=True, name="ct-brw-writer")
                self._writer.start()
            self._ready.notify()

    def _write(self):
        while True:
            with self._ready:
                while not self._outbound and not self.closed:
                    self._ready.wait()
                if self.closed:
                    return
                data = self._outbound.popleft()
            try:
                self.stream.write(data)
                self.stream.flush()
            except (OSError, ValueError):
                self.close()
                return

    def close(self):
        with self._ready:
            self.closed = True
            self._outbound.clear()
            self._ready.notify_all()
        for pending in list(self.pending.values()):
            pending.event.set()
        if self.connection is not None:
            with contextlib.suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)

    def health_peer(self):
        return dict(
            id=self.id,
            browser=self.browser_name,
            capabilities=sorted(self.capabilities),
            diagnostics=dict(self.diagnostics),
            callsV2=self.calls_v2,
            wholeTabService=self.whole_tab,
            # Automatic recording needs calls-v2; an older companion records manually only.
            automaticVerified=self.calls_v2,
            browserHealth=self.health,
            busyTabs=self.busy_tabs(),
        )
