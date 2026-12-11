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
from uuid import uuid4

from .browser_wire import read_packet, send_packet
from .recording_session import ProtocolError
from .refusals import StartCancelled
from .session_clock import SessionClock

LOG = logging.getLogger(__name__)
KEEP_FINISHED = 20


class CaptureRegistry:
    def __init__(self, changed, *, parent=None, tap_factory=None):
        self.changed = changed  # changed(capture, event), on any thread, never under our lock
        self.parent, self.tap_factory = parent, tap_factory
        self.lock = threading.RLock()
        self.captures = {}  # captureId -> BrowserCapture
        self.asks = {}  # host command requestId -> (key, automatic)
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

    def by_directory(self, directory):
        with self.lock:
            return next(
                (c for c in self.captures.values() if c.directory is not None and str(c.directory) == directory),
                None,
            )

    def live(self):
        return [c for c in self.values() if not c.finished]

    # -- starts --------------------------------------------------------------

    def expect(self, request_id, key, automatic):
        """The service asked the companion to start `key`: its native Start echoes request_id."""
        with self.lock:
            self.asks[request_id] = (key, automatic)
            while len(self.asks) > 64:
                del self.asks[next(iter(self.asks))]

    def forget_ask(self, request_id):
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

    def _new(self, capture_id, key, automatic, route):
        from .browser_capture import BrowserCapture

        capture = BrowserCapture(self.changed, parent=self.parent, tap_factory=self.tap_factory)
        capture.key, capture.automatic, capture.route = key, automatic, route
        with self.lock:
            if self.closing.is_set():
                raise ProtocolError("state", "Recording start was cancelled")
            if capture_id in self.captures:
                raise ProtocolError("state", "A capture with this identity already exists")
            self.captures[capture_id] = capture
        return capture

    def _admit(self, packet):
        """(key, automatic) of a native Start, from the host ask it echoes."""
        if packet.get("type") != "start" or packet.get("independent") is not True:
            raise ProtocolError("state", "Expected an independent recording start")
        if not isinstance(packet.get("captureId"), str) or not packet["captureId"]:
            raise ProtocolError("state", "Invalid independent capture identity")
        with self.lock:
            ask = self.asks.pop(packet.get("requestId"), None) if "requestId" in packet else None
        if ask is not None:
            return ask
        if packet.get("mode") == "tab" and "requestId" not in packet:
            # A whole-tab popup Start has its own browser grant and no host ask;
            # it never opens the native microphone.
            if packet.get("microphone") is not False:
                raise StartCancelled("Whole-tab Start requires the microphone off")
            return None, False
        raise StartCancelled("Independent native Start requires its exact host requestId")

    def start_fallback(self, key, *, automatic=True, route="pipewire", refusals=(), title="", native_me=True):
        """The computer's sound as The others (and the microphone as Me): the
        Linux fallback for a browser call the companion cannot hook, and a
        Record the companion rejected (D58: `refusals` holds its refusal)."""
        capture_id = str(uuid4())
        capture = self._new(capture_id, key, automatic, route)
        capture.browser_lost = True
        clock = SessionClock()
        try:
            capture.start(
                dict(
                    type="start",
                    version=1,
                    captureId=capture_id,
                    timelineOriginMs=clock.origin_ms,
                    microphone=True,
                    title=title,
                ),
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
        capture, problem, spans = None, None, set()
        try:
            while (packet := read_packet(stream)) is not None:
                try:
                    if capture is None:
                        key, automatic = self._admit(packet)
                        capture = self._new(packet["captureId"], key, automatic, "browser")
                        # Me comes from the page sender when the companion records it.
                        result = capture.start(packet, native_me=packet.get("captureLocal") is not True)
                    else:
                        result = capture.handle(packet)
                        if packet.get("type") == "track" and isinstance(packet.get("id"), str):
                            spans.add(packet["id"])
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
