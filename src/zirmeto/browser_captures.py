# SPDX-License-Identifier: GPL-3.0-or-later
"""The service's recordings: the audio role and the PipeWire fallback.

Every browser capture is a service capture (D-1409): the thin audio host
(browser_host.py) relays the companion's audio packets here, and one
BrowserCapture writes each recording. The Linux fallback is the same
BrowserCapture recording the computer's sound and the microphone (Me / The
others). This module has its own lock; it never takes the inventory's.
"""

import contextlib
import logging
import threading
import time
from uuid import uuid4

from .browser_wire import read_packet, send_packet
from .recording_session import ProtocolError
from .refusals import StartCancelled
from .session_clock import SessionClock

LOG = logging.getLogger(__name__)
KEEP_FINISHED = 20


class CaptureRegistry:
    def __init__(self, changed, *, parent=None, tap_factory=None, whole_tab=None):
        self.changed = changed  # changed(capture, event), on any thread, never under our lock
        self.parent, self.tap_factory = parent, tap_factory
        # whole_tab() -> whether a connected companion configured whole-tab-service-v1;
        # called under our lock, so it never takes the inventory's.
        self.whole_tab = whole_tab or (lambda: False)
        self.lock = threading.RLock()
        self.captures = {}  # captureId -> BrowserCapture
        self.asks = {}  # host command requestId -> (key, automatic, policy serial)
        self.closing = threading.Event()

    # -- lookup --------------------------------------------------------------

    def values(self):
        with self.lock:
            return list(self.captures.values())

    def get(self, capture_id):
        with self.lock:
            return self.captures.get(capture_id)

    def for_key(self, key):
        """The unfinished capture recording `key`, if any."""
        with self.lock:
            return next((c for c in self.captures.values() if getattr(c, "key", None) == key and not c.finished), None)

    def for_serial(self, serial, *, live=False):
        """The capture policy recording `serial` opened (with live, only an
        unfinished one), if any. Serials are unique: never another recording
        of the same tab, such as one still saving."""
        if serial is None:
            return None
        with self.lock:
            return next(
                (
                    c
                    for c in reversed(self.captures.values())
                    if getattr(c, "policy_serial", None) == serial and not (live and c.finished)
                ),
                None,
            )

    def by_directory(self, directory):
        with self.lock:
            return next(
                (c for c in self.captures.values() if c.directory is not None and str(c.directory) == directory),
                None,
            )

    def live(self):
        return [c for c in self.values() if not c.finished]

    # -- starts --------------------------------------------------------------

    def expect(self, request_id, key, automatic, serial=None):
        """The service asked the companion to start `key`: its native Start echoes request_id."""
        with self.lock:
            self.asks[request_id] = (key, automatic, serial)
            while len(self.asks) > 64:
                del self.asks[next(iter(self.asks))]

    def forget_ask(self, request_id):
        """Revoke an ask. Admission takes the ask and registers its capture under
        one lock: afterwards the capture is in `captures`, or never will be."""
        with self.lock:
            self.asks.pop(request_id, None)

    def bind(self, capture_id, key):
        """A companion session names its capture: the popup's whole-tab start has no ask."""
        with self.lock:
            capture = self.captures.get(capture_id)
            if capture is not None and getattr(capture, "key", None) is None:
                capture.key = key

    def key_of(self, capture):
        """The capture's key; one without a tab (or its tab not reported yet) gets its own."""
        with self.lock:
            if capture.key is None:
                capture.key = ("capture", capture.capture_id)
            return capture.key

    def _new(self, capture_id, key, automatic, route, *, serial=None, admit=None):
        """A registered capture. With admit, the (captureId, key, automatic,
        serial) it returns under the registry lock (a native Start's ask) name it."""
        from .browser_capture import BrowserCapture

        capture = BrowserCapture(self.changed, parent=self.parent, tap_factory=self.tap_factory)
        with self.lock:
            if self.closing.is_set():
                raise ProtocolError("state", "Recording start was cancelled")
            if admit is not None:
                capture_id, key, automatic, serial = admit()
            if capture_id in self.captures:
                raise ProtocolError("state", "A capture with this identity already exists")
            capture.key, capture.automatic, capture.route = key, automatic, route
            capture.policy_serial = serial
            self.captures[capture_id] = capture
        return capture

    def _admit(self, packet):
        """(captureId, key, automatic, serial) of a native Start: the service's own ask,
        which it echoes, or the popup's "Record the whole tab" (legacy, or
        independent with whole-tab-service-v1). Called under
        the registry lock (_new), so a revoked ask admits nothing."""
        if packet.get("type") != "start":
            raise ProtocolError("state", "Expected a recording start")
        if packet.get("independent") is not True:
            if any(field in packet for field in ("requestId", "captureId", "microphone")):
                raise ProtocolError("state", "Expected an independent recording start")
            # The popup's whole-tab Start: the browser's own grant (activeTab), one tab
            # track, no host ask, and never the native microphone. It names no
            # identity, so the service gives it one.
            packet.update(
                independent=True,
                captureId=str(uuid4()),
                timelineOriginMs=int(time.time() * 1000),
                microphone=False,
                mode="tab",
            )
            return packet["captureId"], None, False, None
        if not isinstance(packet.get("captureId"), str) or not packet["captureId"]:
            raise ProtocolError("state", "Invalid independent capture identity")
        if packet.get("mode") == "tab":
            # whole-tab-service-v1: the popup's whole-tab click, independent. It answers
            # no host ask (a pending one stays pending for its own requestId), and it
            # never opens the microphone or any other local input.
            if (
                "requestId" in packet
                or packet.get("microphone") is not False
                or packet.get("captureLocal") is not False
                or not self.whole_tab()
            ):
                raise StartCancelled("Whole-tab Start refused: it needs whole-tab-service-v1 and no local input")
            return packet["captureId"], None, False, None
        ask = self.asks.pop(packet.get("requestId"), None) if "requestId" in packet else None
        if ask is not None:
            return (packet["captureId"], *ask)
        raise StartCancelled("Independent native Start requires its exact host requestId")

    def _resume(self, packet):
        """D52.3c: attach this new audio transport to the live recording that lost
        its own, or refuse and change nothing (the caller keeps no capture)."""
        from .browser_capture import RESUME_FEATURE, ResumeRefused

        features = packet.get("features")
        if (
            packet.get("version") != 1
            or packet.get("independent") is not True
            or not isinstance(features, list)
            or RESUME_FEATURE not in features
        ):
            raise ResumeRefused("Invalid resume request")
        target = self.get(packet.get("captureId"))
        if target is None or target.finished:
            raise ResumeRefused()
        try:
            return target, target.resume(packet)
        except ResumeRefused as error:
            # D58 #10: in the recording's own folder, once per ask.
            target.refuse_resume(packet, str(error), request_id=packet.get("requestId"))
            raise

    def start_fallback(
        self,
        key,
        *,
        automatic=True,
        route="pipewire",
        refusals=(),
        title="",
        native_me=True,
        serial=None,
        call_generation=None,
    ):
        """The computer's sound as The others (and the microphone as Me): the
        Linux fallback for a browser call the companion cannot hook, and a
        Record the companion rejected (D58: `refusals` holds its refusal; it
        names the tab's call, `call_generation`, which a resume must match)."""
        capture_id = str(uuid4())
        capture = self._new(capture_id, key, automatic, route, serial=serial)
        capture.browser_lost = True
        clock = SessionClock()
        message = dict(
            type="start",
            version=1,
            captureId=capture_id,
            timelineOriginMs=clock.origin_ms,
            microphone=True,
            title=title,
        )
        if call_generation is not None:
            message["callGeneration"] = call_generation
        try:
            capture.start(
                message,
                others_source="system",
                reason="missing",
                refusals=refusals,
                session_clock=clock,
                native_me=native_me,
            )
        except Exception as error:
            capture.stop(str(error), user_stopped=False)
            self._prune(capture)
            raise
        return capture

    # -- the audio role ------------------------------------------------------

    def serve_audio(self, stream):
        """One thin audio host: native Start, then the capture's packets, until EOF."""
        capture, problem, spans, whole_tab = None, None, set(), False
        try:
            while (packet := read_packet(stream)) is not None:
                try:
                    if capture is None and packet.get("type") == "resume":
                        capture, result = self._resume(packet)
                    elif capture is None:
                        whole_tab = packet.get("independent") is not True
                        capture = self._new(None, None, False, "browser", admit=lambda: self._admit(packet))
                        # Me comes from the page sender when the companion records it.
                        result = capture.start(packet, native_me=packet.get("captureLocal") is not True)
                    else:
                        if whole_tab and packet.get("type") == "stop":
                            packet.setdefault("captureId", capture.capture_id)  # the identity we gave it
                        result = capture.handle(packet)
                        if packet.get("type") == "track" and isinstance(packet.get("id"), str):
                            spans.add(packet["id"])
                        if capture.browser_lost and capture.browser_ready and not capture.restore_blocked:
                            capture.restore()  # a resumed transport delivers PCM: browser/restored
                except Exception as error:
                    problem = str(error)
                    code = (
                        error.code
                        if isinstance(error, ProtocolError)
                        else "io"
                        if isinstance(error, OSError)
                        else "state"
                    )
                    with contextlib.suppress(OSError, ValueError):
                        send_packet(stream, dict(type="error", code=code, message=problem))
                    break
                try:
                    send_packet(stream, result)
                except (OSError, ValueError):
                    break  # Transport loss, like EOF: the capture keeps its native fallback.
        except (OSError, ValueError) as error:
            LOG.info("Browser audio connection ended: %s", error)
        finally:
            if capture is not None:
                self._audio_closed(capture, spans, problem)

    def _audio_closed(self, capture, spans, problem):
        """A clean loss keeps the recording on its native fallback (computer
        sound for The others); a protocol failure or the service's exit ends it."""
        try:
            if problem or self.closing.is_set():
                LOG.warning(
                    "Browser audio for recording %s ended%s",
                    capture.capture_id,
                    f" with a protocol error: {problem}" if problem else " as the service closed",
                )
                capture.stop(problem, reason="error" if problem else "appQuit", user_stopped=False)
            else:
                with contextlib.suppress(Exception):
                    capture.retire_transport_spans(spans)
                capture.close()
        finally:
            self._prune(capture)

    def _prune(self, capture=None):
        with self.lock:
            if capture is not None and capture.directory is None and capture.finished:
                self.captures = {k: c for k, c in self.captures.items() if c is not capture}
            finished = [k for k, c in self.captures.items() if c.finished]
            for key in finished[:-KEEP_FINISHED]:
                self.captures.pop(key, None)

    def close(self):
        """Finish every live recording (the service is exiting)."""
        self.closing.set()
        for capture in self.live():
            try:
                capture.stop("Recording service closed", user_stopped=False)
            except (OSError, ValueError, TimeoutError):
                LOG.exception("Could not finish a recording while closing")
