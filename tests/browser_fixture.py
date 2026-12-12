# SPDX-License-Identifier: GPL-3.0-or-later
"""A private browser service with a synthetic companion and synthetic devices.

`service` runs the real BrowserService on a private socket. `Companion` is the
calls-v2 companion as the thin control host relays it: it answers Start
commands and, like the extension, opens the recording's audio link with the
host ask's requestId. `Tap` stands in for the native microphone and computer
sound.
"""

import base64
import contextlib
import struct
import threading
import time
import uuid

from cassini_talk.browser_service import BrowserService, connect, read_packet, request, send_packet
from cassini_talk.call_history import CallHistory

BOUND = 20


class Tap:
    instances = []

    def __init__(self, kind, origin, append, failed, *, level):
        self.kind, self.append = kind, append
        self.started = self.stopped = False
        self.instances.append(self)

    def start(self):
        self.started = True
        self.append(struct.pack("<hhhh", 100, 200, 300, 400), 100)

    def stop(self):
        self.stopped = True


def wait_for(predicate, timeout=BOUND, message="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError(f"Timed out waiting for {message}")


class Clock:
    """A settable monotonic clock (seconds) for the policy's timers."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def serve_private(tmp_path):
    """A private BrowserService on its own socket, with synthetic devices: (service, worker)."""
    Tap.instances = []
    history = tmp_path / "history.jsonl"
    browser = BrowserService(
        tmp_path / "config.json",
        capture_parent=tmp_path / "library",
        tap_factory=Tap,
        history=CallHistory(history),
        linux=True,
        command_timeout=5,
    )
    browser.history_path = history
    browser.path = tmp_path / "broker/browser.sock"
    ready = threading.Event()
    worker = threading.Thread(target=browser.serve, args=(browser.path, ready), daemon=True)
    worker.start()
    assert ready.wait(BOUND)
    return browser, worker


def close_private(browser, worker):
    browser.close()
    worker.join(BOUND)
    assert not worker.is_alive(), "The private browser service did not exit"


class Audio:
    """One recording's audio link, as the thin audio host relays it."""

    def __init__(self, path, start):
        self.connection = connect(path, timeout=BOUND)
        self.stream = self.connection.makefile("rwb")
        send_packet(self.stream, dict(role="audio"))
        self.capture_id = start.get("captureId")  # None: the popup's whole-tab Start
        self.started = self.send(start)

    def send(self, packet):
        send_packet(self.stream, packet)
        return read_packet(self.stream)

    handle = send

    def remote(self, identifier="them", *, loud=False, ms=200):
        self.send(dict(type="track", id=identifier, label="Other", kind="remote", sampleRate=48000, channels=1))
        sample = 8000 if loud else 1
        pcm = struct.pack("<h", sample) * (48 * ms)
        return self.send(
            dict(type="audio", id=identifier, sequence=0, offsetMs=200, pcm=base64.b64encode(pcm).decode())
        )

    def close(self):
        with contextlib.suppress(OSError):
            self.stream.close()
            self.connection.close()


def start_packet(capture_id, *, request_id=None, microphone=True, capture_local=True, mode=None, title="Meeting"):
    packet = dict(
        type="start",
        version=1,
        independent=True,
        captureId=capture_id,
        timelineOriginMs=int(time.time() * 1000),
        microphone=microphone,
        title=title,
        captureLocal=capture_local,
    )
    if capture_local is None:
        del packet["captureLocal"]  # An older companion (before sender-me-v1)
    if request_id is not None:
        packet["requestId"] = request_id
    if mode is not None:
        packet["mode"] = mode
    return packet


class Companion:
    """A calls-v2 companion on the control link."""

    def __init__(
        self,
        path,
        *,
        capabilities=("calls-v2", "sender-me-v1"),
        instance="browser-1",
        answer=True,
        hello=None,
        microphone=None,
    ):
        self.path = path
        self.connection = connect(path, timeout=BOUND)
        self.stream = self.connection.makefile("rwb")
        self.lock = threading.Lock()
        self.commands, self.audio, self.closed = [], {}, False
        self.answer = answer  # True: accept and open audio; False: ignore; or a callable(command) -> result
        self.rows = {}
        self.microphone = microphone  # The extension's own microphone choice, if not the command's
        send_packet(self.stream, dict(role="extension", browserName="Synthetic", browserInstance=instance))
        self.send(dict(type="hello", version=1, capabilities=list(capabilities), **(hello or {})))
        # The service configures what hello offered of these (whole-tab-service-v1: D-1409).
        offered = [c for c in ("calls-v2", "whole-tab-service-v1") if c in capabilities]
        if offered:
            assert read_packet(self.stream) == dict(type="configure", capabilities=offered)
            self.send(dict(type="configured", capabilities=offered))
        self.send(dict(type="status", recording=False))
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def send(self, packet):
        with self.lock:
            send_packet(self.stream, packet)

    def meeting(self, tab, *, call=None, hook="ready", title="Meeting", sources=1):
        row = dict(tabId=tab, title=title, url=f"https://meet.example/{tab}", sourceCount=sources, hook=hook)
        if call is not None:
            row["callId"] = call
        self.rows[tab] = row
        self.send(dict(type="meetings", meetings=list(self.rows.values())))

    def gone(self, tab):
        self.rows.pop(tab, None)
        self.send(dict(type="meetings", meetings=list(self.rows.values())))

    def call_started(self, tab, call):
        self.meeting(tab, call=call)
        self.send(dict(type="callStarted", tabId=tab, callId=call))

    def call_ended(self, tab, call, reason="peersClosed"):
        self.send(dict(type="callEnded", tabId=tab, callId=call, reason=reason))

    def _read(self):
        try:
            while (packet := read_packet(self.stream)) is not None:
                if packet.get("type") == "command":
                    self.commands.append(packet)
                    threading.Thread(target=self._command, args=(packet,), daemon=True).start()
                elif packet.get("type") == "recordRequestResult":
                    self.commands.append(packet)
        except (OSError, ValueError):
            pass
        finally:
            self.closed = True

    def _command(self, packet):
        if packet["action"] == "stop":
            audio = self.audio.pop(packet["tabId"], None)
            if audio is not None:
                audio.close()
            with contextlib.suppress(OSError, ValueError):
                self.send(dict(type="result", requestId=packet["requestId"], ok=True))
            return
        if self.answer is False:
            return
        if callable(self.answer):
            result = self.answer(packet)
        else:
            # A fresh identity per Start, as the companion's UUIDs: the service
            # refuses an identity it already holds, even a finished one.
            capture = f"capture-{packet['tabId']}-{uuid.uuid4()}"
            title = self.rows.get(packet["tabId"], {}).get("title", "Meeting")
            self.audio[packet["tabId"]] = Audio(
                self.path,
                start_packet(
                    capture,
                    request_id=packet["requestId"],
                    microphone=packet["microphone"] if self.microphone is None else self.microphone,
                    capture_local=packet["captureLocal"],
                    title=title,
                ),
            )
            result = dict(ok=True)
        with contextlib.suppress(OSError, ValueError):
            self.send(dict(type="result", requestId=packet["requestId"], **result))

    def started(self, tab):
        return wait_for(lambda: self.audio.get(tab), message=f"audio for tab {tab}")

    def close(self):
        with contextlib.suppress(OSError):
            self.connection.shutdown(2)
        with contextlib.suppress(OSError):
            self.stream.close()
            self.connection.close()


def status(service):
    return request(path=service.path)


def history(service):
    from cassini_talk import call_history

    return call_history.read(service.history_path)


def remote(client, identifier):
    """A remote source on a capture (or anything with handle()), with one PCM chunk."""
    client.handle(dict(type="track", id=identifier, label="Other", kind="remote", sampleRate=48000, channels=1))
    client.handle(
        dict(type="audio", id=identifier, sequence=0, offsetMs=200, pcm=base64.b64encode(b"\x01\x00" * 4).decode())
    )


def local(client, identifier, source_track_id="me"):
    client.handle(
        dict(
            type="track",
            id=identifier,
            label="Microphone",
            kind="local",
            sourceTrackId=source_track_id,
            sampleRate=48000,
            channels=1,
        )
    )
    client.handle(
        dict(type="audio", id=identifier, sequence=0, offsetMs=200, pcm=base64.b64encode(b"\x01\x00" * 4).decode())
    )


def asked_audio(service, path, capture_id, *, key=("synthetic", 1), automatic=False, **fields):
    """A recording's audio link whose Start the service asked for (its host requestId)."""
    request_id = "ask-" + capture_id
    service.registry.expect(request_id, key, automatic)
    return Audio(path, start_packet(capture_id, request_id=request_id, **fields))
