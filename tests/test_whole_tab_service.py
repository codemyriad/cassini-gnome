# SPDX-License-Identifier: GPL-3.0-or-later
"""The popup's "Record the whole tab" as an independent service capture
(SPEC-CONTROL "Whole-tab service capture", whole-tab-service-v1; D-1409).

A page without WebRTC (a video) reports no sources for its whole life: the
recording still runs after ten seconds, call signals never end it, and the
recording view's meter role gets "The others" columns for its tab audio.
"""

import base64
import json
import math
import struct
import threading
import time
import uuid
from pathlib import Path

import pytest
from browser_fixture import BOUND, Audio, Clock, Companion, Tap, history, status, wait_for

from cassini_talk.browser_service import connect, read_packet, request, send_packet

ROOT = Path(__file__).resolve().parents[1]
VECTORS = json.loads((ROOT / "browser-protocol/conformance/control/whole-tab-lifecycle-vectors.json").read_text())
WHOLE_TAB = ("calls-v2", "sender-me-v1", "whole-tab-service-v1")
TAB = 7


def tab_start(capture_id=None, **fields):
    """The extension's independent whole-tab Start (background.js, 0.2.47+)."""
    packet = dict(
        type="start",
        version=1,
        title="A video",
        features=["source-outcomes-v1"],
        independent=True,
        mode="tab",
        microphone=False,
        captureLocal=False,
        captureId=capture_id or str(uuid.uuid4()),
        timelineOriginMs=int(time.time() * 1000),
    )
    packet.update(fields)
    return {k: v for k, v in packet.items() if v is not None}


def busy(packet):
    """The extension refuses any Start while its whole-tab capture holds the offscreen document."""
    return dict(ok=False, error="A recording is already running.", code="busy")


def tone(ms, *, channels=2, amplitude=6000):
    frames = 48 * ms
    samples = [int(amplitude * math.sin(2 * math.pi * 440 * i / 48000)) for i in range(frames)]
    return b"".join(struct.pack("<h", s) * channels for s in samples)


def send_tab_audio(audio, ms=1000, *, chunk=200):
    for sequence, offset in enumerate(range(0, ms, chunk)):
        pcm = base64.b64encode(tone(chunk)).decode()
        reply = audio.send(dict(type="audio", id="tab", sequence=sequence, offsetMs=offset, pcm=pcm))
        assert reply["type"] == "ack", reply


def declare_tab(audio):
    reply = audio.send(dict(type="track", id="tab", label="Tab audio", kind="tab", sampleRate=48000, channels=2))
    assert reply["type"] == "ack", reply


def whole_tab(service, companion, capture_id):
    """A live whole-tab capture on TAB, bound to its tab by the browser's status."""
    wait_for(service._whole_tab_configured, message="whole-tab-service-v1 configured")
    audio = Audio(service.path, tab_start(capture_id))
    assert audio.started["type"] == "started", audio.started
    session = dict(tabId=TAB, recording=True, captureId=capture_id, mode="tab", path=audio.started["path"])
    companion.send(dict(type="status", recording=True, tabId=TAB, sessions=[session]))
    capture = service.registry.get(capture_id)
    wait_for(lambda: capture.key == ("browser-1", TAB), message="the capture bound to its tab")
    return audio, capture


def synced(service, companion, capture_id, marker):
    """Wait until the service has read everything the companion sent before this:
    one control link is read in order, and its status names the capture's session."""
    session = dict(tabId=TAB, recording=True, captureId=capture_id, mode="tab", message=marker)
    companion.send(dict(type="status", recording=True, tabId=TAB, sessions=[session]))
    wait_for(
        lambda: any(p.sessions.get(TAB, {}).get("message") == marker for p in list(service.peers.values())),
        message=f"the service read {marker}",
    )


def stops(companion):
    return [c for c in companion.commands if c.get("action") == "stop"]


def run_policy(service):
    """Fire whatever the policy has due now (the timer thread waits in wall-clock time)."""
    with service.lock:
        submission = service._enqueue(service.policy.advance(service._now()))
    service._launch(submission)


def meter_columns(service, path, feed):
    """Subscribe like the recording view (meter role), run feed(), and return the
    columns of each side received until "The others" has some."""
    connection = connect(service.path, timeout=BOUND)
    stream = connection.makefile("rwb")
    try:
        send_packet(stream, dict(role="meter", path=path))
        assert read_packet(stream)["type"] == "columns"  # subscribed
        feed()
        lanes = dict(me=[], others=[])
        deadline = time.monotonic() + BOUND
        while not lanes["others"] and time.monotonic() < deadline:
            packet = read_packet(stream)
            assert packet["type"] == "columns", packet
            for side, rows in packet["lanes"].items():
                lanes[side] += rows
        return lanes
    finally:
        stream.close()
        connection.close()


def test_whole_tab_service_v1_is_configured_only_when_the_companion_offers_it(service):
    older = Companion(service.path, instance="older")  # the fixture asserts configure == ["calls-v2"]
    try:
        wait_for(lambda: len(service.peers) == 1)
        assert not service._whole_tab_configured()
    finally:
        older.close()
    newer = Companion(service.path, capabilities=WHOLE_TAB, instance="newer")
    try:
        wait_for(service._whole_tab_configured, message="whole-tab-service-v1 configured")
        (peer,) = wait_for(lambda: status(service)["browserPeers"])
        assert peer["callsV2"] and peer["wholeTabService"]
    finally:
        newer.close()


def test_a_whole_tab_recording_without_webrtc_runs_past_ten_seconds_with_its_spectrogram(service):
    """D-1409 acceptance: a video page (no WebRTC, sourceCount 0 throughout) is still
    recording after 10 s on the policy's clock, and "The others" spectrogram gets frames."""
    clock = service.clock = Clock()
    request("configure", path=service.path, autoRecord=True)
    companion = Companion(service.path, capabilities=WHOLE_TAB, answer=busy)
    try:
        companion.meeting(TAB, sources=0, title="A video")
        audio, capture = whole_tab(service, companion, "tab-1")
        assert not [t for t in Tap.instances if t.kind == "microphone"]
        row = wait_for(lambda: next((s for s in status(service)["statuses"] if s.get("tabId") == TAB), None))
        assert row["recording"] and not row["automatic"] and row["route"] == "browser"

        def feed():
            declare_tab(audio)
            send_tab_audio(audio)

        lanes = meter_columns(service, row["path"], feed)
        assert lanes["others"] and not lanes["me"]
        assert capture.snapshot()["levels"][1] > 0

        # 10.5 s of a page that never reports a source, on the policy's own clock.
        start = clock.now
        for step in range(0, 10501, 500):
            clock.now = start + step / 1000
            companion.meeting(TAB, sources=0, title="A video")
            synced(service, companion, "tab-1", f"step-{step}")
            run_policy(service)
        assert not capture.finished and not capture.stopping and not capture.browser_lost
        assert not stops(companion)
        assert status(service)["statuses"][0]["recording"]
        assert not [t for t in Tap.instances if t.kind in ("system", "microphone")]

        # The app's Stop ends it, and tells the browser which recording.
        request("stop", path=service.path, id=row["id"])
        wait_for(lambda: capture.finished, message="the whole-tab recording saved")
        (stop,) = stops(companion)
        assert stop["tabId"] == TAB and stop["captureId"] == "tab-1" and stop["reason"] == "user"
        manifest = json.loads((Path(row["path"]) / "session.json").read_text())
        assert manifest["state"] == "completed", manifest.get("problem")
        assert [t["kind"] for t in manifest["tracks"]] == ["tab"]
    finally:
        companion.close()


@pytest.mark.parametrize("case", VECTORS["admission"], ids=lambda case: case["name"])
def test_shared_whole_tab_admission_vectors(service, case):
    capabilities = WHOLE_TAB if case["configured"] else ("calls-v2", "sender-me-v1")
    companion = Companion(service.path, capabilities=capabilities)
    ask = "ask-1"
    try:
        wait_for(lambda: service.peers and next(iter(service.peers.values())).calls_v2)
        if case["configured"]:
            wait_for(service._whole_tab_configured, message="whole-tab-service-v1 configured")
        if case["pendingAsk"]:
            service.registry.expect(ask, ("browser-1", TAB), True, 1)
        fields = {k: case["start"].get(k) for k in ("independent", "mode", "microphone", "captureLocal", "requestId")}
        audio = Audio(service.path, tab_start(**fields))
        try:
            admitted = audio.started["type"] == "started"
            assert admitted is (case["expect"]["result"] == "admit"), audio.started
            if not admitted:
                assert audio.started["type"] == "error"
                assert not service.registry.live()
            else:
                assert not service.registry.live()[0].automatic
            assert not [t for t in Tap.instances if t.kind == "microphone"]
            if case["pendingAsk"]:
                assert ask in service.registry.asks, "a whole-tab Start never claims a host ask"
        finally:
            audio.close()
    finally:
        companion.close()


def test_shared_whole_tab_track_kind_vectors(service):
    companion = Companion(service.path, capabilities=WHOLE_TAB)
    try:
        audio, capture = whole_tab(service, companion, "tab-kinds")
        for number, item in enumerate(VECTORS["trackKinds"]):
            identifier = f"span-{number}"
            reply = audio.send(
                dict(type="track", id=identifier, label=item["kind"], kind=item["kind"], sampleRate=48000, channels=1)
            )
            if item["expect"] == "accept":
                assert reply["type"] == "ack", reply
            else:
                assert reply["type"] == "error" and reply["code"] == "source", (item, reply)
            # A refused span leaves the capture and its connection running.
            assert not capture.finished and not capture.stopping
        assert audio.send(dict(type="stop", reason="user", captureId="tab-kinds"))["type"] == "stopped"
    finally:
        companion.close()


def _row(companion, step):
    """Apply one vector step's page inventory (and calls-v2 event) on the control link."""
    calls = step.get("callsV2") or {}
    if step["pageState"] is None or step.get("rowPresent") is False:
        companion.gone(TAB)
    else:
        call = calls.get("snapshotCallId", calls.get("callId") if calls.get("event") == "callStarted" else None)
        companion.meeting(TAB, call=call, sources=step["sourceCount"] or 0, title="A video")
    if calls.get("event") == "callStarted":
        companion.call_started(TAB, calls["callId"])
    elif calls.get("event") == "callEnded":
        companion.call_ended(TAB, calls["callId"], calls["reason"])


@pytest.mark.parametrize(
    "case",
    # A closed tab is the extension's to end on calls-v2: it sends the capture's own
    # Stop (tabClosed), and its control link reports no pageState the app could time.
    [c for c in VECTORS["cases"] if not any(s["pageState"] == "closed" for s in c["steps"])],
    ids=lambda case: case["name"],
)
def test_shared_whole_tab_lifecycle_vectors(service, case):
    """Call rules never end a whole-tab capture; only a closed transport does (as error,
    without computer sound). Steps run on the policy's injected clock (D88)."""
    clock = service.clock = Clock()
    request("configure", path=service.path, autoRecord=True)
    service.pipewire_changed(True, True)  # the computer-sound fallback is eligible throughout
    companion = Companion(service.path, capabilities=WHOLE_TAB, answer=busy)
    try:
        companion.meeting(TAB, sources=0, title="A video")
        audio, capture = whole_tab(service, companion, f"tab-{case['name']}")
        declare_tab(audio)
        start, ended = clock.now, False
        for step in case["steps"]:
            clock.now = start + step["atMs"] / 1000
            if step.get("controlAlive") is False:
                if not companion.closed:
                    companion.close()
                    wait_for(lambda: not service.peers, message="the control link closed")
            else:
                if companion.closed:
                    companion = Companion(service.path, capabilities=WHOLE_TAB, answer=busy)
                _row(companion, step)
                synced(service, companion, capture.capture_id, f"at-{step['atMs']}")
            if step.get("transportAlive") is False and not ended:
                audio.close()
                ended = True
            run_policy(service)
            if "stop:error" in step["expect"]:
                wait_for(lambda: capture.finished, message="the whole-tab recording ended")
                assert capture.end_reason == "error"
            else:
                assert step["expect"] == [], step
                assert ended or not (capture.finished or capture.stopping or capture.browser_lost), step
        if not ended:
            assert not stops(companion)
        assert not [t for t in Tap.instances if t.kind in ("system", "microphone")], "never computer sound"
        assert not [e for e in history(service) if e["event"] == "fallbackStarted"]
    finally:
        companion.close()


@pytest.mark.parametrize(
    ("values", "calls_v2", "whole_tab"),
    [
        (["calls-v2", "whole-tab-service-v1"], True, True),
        (["whole-tab-service-v1"], False, True),
        (["calls-v2"], True, False),
        ([], False, False),
        (["calls-v2", "calls-v2"], False, False),
        (["calls-v2", "call-signals-v1"], False, False),
        ([{"calls-v2": True}], False, False),
        ("calls-v2", False, False),
    ],
)
def test_configured_echo_is_validated(values, calls_v2, whole_tab):
    from cassini_talk.browser_peer import BrowserPeer

    peer = BrowserPeer(None, None)
    peer.configured(dict(type="configured", capabilities=values))
    assert (peer.calls_v2, peer.whole_tab) == (calls_v2, whole_tab)


class HeldBusy:
    """The extension's busy refusal of an automatic Start, held until released
    (an event gate, D88): the Start is still awaiting the browser meanwhile."""

    def __init__(self):
        self.asked, self.release = threading.Event(), threading.Event()

    def __call__(self, packet):
        self.asked.set()
        assert self.release.wait(BOUND), "the test never released the Start"
        return busy(packet)


def _app_stop_last(service, companion, capture, row):
    """The app's own Stop of the whole-tab recording: the peer writes commands in
    order, so any Stop the service sent before it has reached the companion too."""
    request("stop", path=service.path, id=row["id"])
    wait_for(lambda: capture.finished, message="the whole-tab recording saved")
    wait_for(lambda: any(s.get("captureId") == capture.capture_id for s in stops(companion)))
    return stops(companion)


def test_a_cancelled_automatic_start_never_stops_the_whole_tab_recording(service):
    """An automatic Start asked while the popup's whole tab records waits for the
    browser's busy; the call ends meanwhile. Retiring that Start must not send a
    Stop without captureId, which the extension applies to the whole-tab session."""
    request("configure", path=service.path, autoRecord=True)
    gate = HeldBusy()
    companion = Companion(service.path, capabilities=WHOLE_TAB, answer=gate)
    key = ("browser-1", TAB)
    try:
        companion.meeting(TAB, sources=0, title="A video")
        audio, capture = whole_tab(service, companion, "tab-held")
        declare_tab(audio)
        row = wait_for(lambda: next((s for s in status(service)["statuses"] if s.get("tabId") == TAB), None))

        companion.call_started(TAB, "call-1")
        assert gate.asked.wait(BOUND), "the policy asked the browser for an automatic Start"
        assert service.pending_starts[key]["previous_capture"] == "tab-held"
        companion.call_ended(TAB, "call-1")
        wait_for(lambda: service.policy.recording(key) is None, message="the call's recording stopped")
        gate.release.set()  # the browser's busy arrives after callEnded
        wait_for(lambda: key not in service._queues and key not in service.pending_starts)
        synced(service, companion, "tab-held", "after-call")

        assert not capture.finished and not capture.stopping and not capture.browser_lost
        (stop,) = _app_stop_last(service, companion, capture, row)
        assert stop["captureId"] == "tab-held"
        assert not [t for t in Tap.instances if t.kind in ("system", "microphone")]
    finally:
        gate.release.set()
        companion.close()


def test_a_timed_out_automatic_start_never_stops_the_whole_tab_recording(service):
    """The browser never answers the automatic Start: its timeout cleanup retires
    it without ending the whole-tab recording that holds the tab."""
    service.command_timeout = 0.05  # no answer ever comes; nothing measures elapsed time
    request("configure", path=service.path, autoRecord=True)
    companion = Companion(service.path, capabilities=WHOLE_TAB, answer=False)
    key = ("browser-1", TAB)
    try:
        companion.meeting(TAB, sources=0, title="A video")
        audio, capture = whole_tab(service, companion, "tab-timeout")
        declare_tab(audio)
        row = wait_for(lambda: next((s for s in status(service)["statuses"] if s.get("tabId") == TAB), None))

        companion.call_started(TAB, "call-1")
        wait_for(lambda: any(c.get("action") == "start" for c in companion.commands), message="the automatic Start")
        wait_for(lambda: any(e["event"] == "startFailed" for e in history(service)), message="the Start timed out")
        wait_for(lambda: key not in service._queues and key not in service.pending_starts)

        assert not capture.finished and not capture.stopping and not capture.browser_lost
        (stop,) = _app_stop_last(service, companion, capture, row)
        assert stop["captureId"] == "tab-timeout"
    finally:
        companion.close()
