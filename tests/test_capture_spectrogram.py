# SPDX-License-Identifier: GPL-3.0-or-later
"""The picture observes committed browser/native PCM outside capture locks."""

import base64
import ctypes.util
import time
import wave

import pytest
from test_browser_capture import Tap
from test_spectro_analysis import tone

from cassini_talk.browser_capture import BrowserCapture


@pytest.fixture(autouse=True)
def real_fft():
    if ctypes.util.find_library("gstfft-1.0") is None:
        pytest.skip("Install GStreamer base for the recording/GUI gate")


def capture_at(root, microphone=False, others_source="browser", opened_at=None):
    capture = BrowserCapture(lambda *_: None, parent=root, tap_factory=Tap)
    if opened_at is not None:
        capture.elapsed_ms = lambda: opened_at
    capture.start(
        dict(
            type="start",
            version=1,
            independent=True,
            captureId="spectrum",
            timelineOriginMs=int(time.time() * 1000),
            microphone=microphone,
        ),
        others_source=others_source,
        reason="missing" if others_source == "system" else "start",
        native_me=microphone,
    )
    return capture


def packet(capture, pcm, sequence=0, offset=0):
    return capture.handle(
        dict(type="audio", id="wire", sequence=sequence, offsetMs=offset, pcm=base64.b64encode(pcm).decode())
    )


def declare(capture, kind="remote", channels=1):
    capture.handle(dict(type="track", id="wire", label="Other", kind=kind, sampleRate=48000, channels=channels))


def read_pcm(capture, identifier):
    track = next(t for t in capture.host.session.manifest["tracks"] if t["id"] == identifier)
    with wave.open(str(capture.directory / track["file"])) as audio:
        return audio.readframes(audio.getnframes())


@pytest.mark.parametrize("kind", ["remote", "application"])
@pytest.mark.parametrize("channels", [1, 2])
def test_browser_pcm_is_unchanged_and_analysis_is_outside_the_owner_lock(tmp_path, monkeypatch, kind, channels):
    capture = capture_at(tmp_path)
    source = capture.spectrogram
    subscription = source.subscribe()
    calls, observe = [], source.observe

    def outside(*args, **kwargs):
        assert not capture.lock._is_owned(), "DSP ran under the recording/selection lock"
        calls.append(kwargs)
        return observe(*args, **kwargs)

    monkeypatch.setattr(source, "observe", outside)
    pcm = tone(4800, channels=channels, amplitude=500)
    try:
        declare(capture, kind, channels)
        packet(capture, pcm)
        assert len(calls) == 1 and calls[0]["data"] == pcm
        assert source.drain(subscription, 100)["others"]
        source.unsubscribe(subscription)
        before = source.calls
        packet(capture, pcm, 1, 100)
        assert source.calls == before and len(calls) == 1 and capture.streams.picture is None
        assert not source.tracks, "hidden producer retained FFT/history after accepting new PCM"
        capture.stop()
        assert read_pcm(capture, "wire") == pcm + pcm
    finally:
        capture.stop()


@pytest.mark.parametrize("kind", ["microphone", "system"])
def test_broker_native_and_readiness_taps_keep_audio_independent_of_picture(tmp_path, monkeypatch, kind):
    capture = capture_at(
        tmp_path,
        microphone=kind == "microphone",
        others_source="system" if kind == "system" else "browser",
        opened_at=0,
    )
    source = capture.spectrogram
    source.subscribe()
    observed, observe = [], source.observe

    def outside(*args, **kwargs):
        assert not capture.lock._is_owned()
        observed.append(kwargs)
        return observe(*args, **kwargs)

    monkeypatch.setattr(source, "observe", outside)
    pcm = tone(4800, amplitude=600)
    try:
        preview, _state = capture._make_native("system", "not-committed")
        preview.start()
        assert not observed, "Readiness PCM reached the analyser"
        identifier, tap = capture.native_taps[kind]
        tap.append(pcm, 100 + 4 * 1000 / 48000)
        assert len(observed) == 1 and observed[0]["kind"] == kind
        assert observed[0]["start_ms"] == 0  # Each side's span starts when it opened.
        source.unsubscribe(next(iter(source.subscribers)))
        tap.append(pcm, 200 + 4 * 1000 / 48000)
        assert not source.tracks and len(observed) == 1
        capture.stop()
        # The tap's readiness PCM from before its side committed is discarded.
        assert read_pcm(capture, identifier) == bytes(9608) + pcm + pcm
    finally:
        capture.stop()


def test_analysis_failure_does_not_reject_a_wire_packet_or_change_saved_pcm(tmp_path, monkeypatch):
    capture = capture_at(tmp_path)
    capture.spectrogram.subscribe()

    def failure(*_args, **_kwargs):
        raise OSError("Synthetic picture failure")

    monkeypatch.setattr(capture.spectrogram, "feed", failure)
    pcm = tone(4800, amplitude=300)
    try:
        declare(capture)
        assert packet(capture, pcm)["type"] == "ack"
        assert capture.spectrogram.problem == "Synthetic picture failure"
        assert not capture.finished and capture.error is None
        packet(capture, pcm, 1, 100)
        capture.stop()
        assert read_pcm(capture, "wire") == pcm + pcm
    finally:
        capture.stop()


def test_deselected_wire_pcm_is_not_analysed_and_new_span_is_declared(tmp_path):
    capture = capture_at(tmp_path, opened_at=0)
    capture.spectrogram.subscribe()
    pcm = tone(4800, amplitude=300)
    try:
        declare(capture)
        packet(capture, pcm)
        capture.elapsed_ms = lambda: 100
        capture.select(True, False)
        assert "wire" in capture.spectrogram.retired
        before = capture.spectrogram.calls
        packet(capture, pcm, 1, 100)
        assert capture.spectrogram.calls == before
        capture.elapsed_ms = lambda: 200
        capture.select(True, True)
        identifier = capture.streams.tracks["wire"].recorded
        assert identifier != "wire" and identifier in capture.spectrogram.known
        packet(capture, pcm, 2, 200)
        assert capture.spectrogram.calls > before
    finally:
        capture.stop()


def test_whole_tab_pcm_reaches_others_after_ten_seconds_without_webrtc(tmp_path, monkeypatch):
    from test_call_lifecycle import Inline

    from cassini_talk.browser_service import BrowserConnection, BrowserService

    now = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    service = BrowserService(tmp_path / "config.json")
    service.workers.shutdown()
    service.workers = Inline()
    browser = BrowserConnection(None)
    service.browsers[browser.id] = browser
    key = "whole-tab"
    start = dict(type="start", independent=True, mode="tab", microphone=False, captureId=key, timelineOriginMs=0)
    capture = BrowserCapture(service._capture_changed, parent=tmp_path)
    capture.start(start, admit=service._native_start_guard(start))
    capture.elapsed_ms = lambda: now[0] * 1000
    service.captures[key] = capture
    row = dict(recording=True, tabId=3, captureId=key, pageState="present")
    browser.meetings[3] = dict(tabId=3, sourceCount=0)
    service._status(browser, dict(recording=True, sessions=[row]))
    try:
        # Even before the first track arrives, a silent page is still recording.
        service.policy()
        now[0] = 10
        service.policy()
        assert capture.snapshot()["recording"] and not capture.browser_lost
        subscription = capture.spectrogram.subscribe(10000)
        declare(capture, "tab", 2)
        assert packet(capture, tone(4800, channels=2), offset=10000)["type"] == "ack"
        lanes = capture.spectrogram.drain(subscription, 10100)
        assert lanes["others"] and not lanes["me"]
        assert capture.snapshot()["levels"][1] > 0
    finally:
        capture.stop()
