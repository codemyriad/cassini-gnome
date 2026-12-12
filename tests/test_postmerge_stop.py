# SPDX-License-Identifier: GPL-3.0-or-later
"""Post-merge Stop review: order real saves with events, never delay guesses."""

import queue
import threading

import pytest

pytest.importorskip("gi")
from test_tap_stall import (  # noqa: E402
    BOUND,
    DrainingTaps,
    drain_across_stop,
    guest_audio,
    in_thread,
    record_live,
    start_capture,
)

from cassini_talk import native_recorder  # noqa: E402
from cassini_talk.recording_session import ProtocolError, RecordingSession  # noqa: E402


def test_invalid_stop_problem_is_refused_before_sealing_or_stopping_devices(tmp_path):
    taps = DrainingTaps()
    capture, clock = start_capture(
        tmp_path, taps, microphone=True, others_source="browser", features=("source-outcomes-v1",)
    )
    tap, _ = record_live(capture, clock)
    tap.drained.set()
    try:
        with pytest.raises(ProtocolError, match="string"):
            capture.handle(dict(type="stop", captureId="stall", problem=123))
        assert not capture.stop_requested.is_set()
        assert not capture.host.session.capture_record.sealed
        assert not tap.draining.is_set() and not capture.finished and not capture.host.session.finished
    finally:
        capture.stop()
        if not capture.host.session.finished:  # Release the original bug's unfinished writer too.
            capture.host.session.finish()


@pytest.mark.parametrize("already_seen", [False, True])
def test_later_nonempty_stop_cannot_rewrite_the_sealed_source_ledger(tmp_path, already_seen):
    taps = DrainingTaps()
    capture, clock = start_capture(
        tmp_path, taps, microphone=True, others_source="browser", features=("source-outcomes-v1",)
    )
    tap, start = record_live(capture, clock)
    source = dict(sourceTrackId="x", kind="remote")
    if already_seen:
        assert (
            capture.handle(
                dict(type="track", id="guest", sourceTrackId="x", kind="remote", sampleRate=48000, channels=1)
            )["type"]
            == "ack"
        )
        assert capture.handle(guest_audio(0, 48000, 0))["type"] == "ack"
    a, result_a = in_thread(
        "stop-a", lambda: capture.handle(dict(type="stop", captureId="stall", discoveredSources=[source]))
    )
    assert tap.draining.wait(BOUND)  # A merged its summary and released the writer lock to drain.
    processed = threading.Event()
    stop = capture.stop

    def observed_stop(*args, **kwargs):
        if threading.current_thread().name == "stop-b":
            processed.set()
        return stop(*args, **kwargs)

    capture.stop = observed_stop

    def second():
        try:
            return capture.handle(dict(type="stop", captureId="stall", discoveredSources=[dict(source, failed=True)]))
        finally:
            processed.set()

    b, result_b = in_thread("stop-b", second)
    try:
        assert processed.wait(BOUND)
        assert capture.host.session.capture_record.seen["x"]["failed"] is False
    finally:
        drain_across_stop(tap, start, clock)
        a.join(BOUND)
        b.join(BOUND)
    assert not a.is_alive() and not b.is_alive() and "error" not in result_a and "error" not in result_b
    assert result_b["value"]["type"] == "error" and result_b["value"]["scope"] == "command"
    assert capture.host.session.manifest["state"] == ("completed" if already_seen else "interrupted")


def test_native_stop_armed_side_respects_the_committed_selection_boundary(tmp_path):
    from test_native_sides import close
    from test_others_armed import QUIET, start

    recorder, _sides, _signals = start(tmp_path, QUIET)
    try:
        with recorder._lock:
            recorder.session.manifest["events"].append(
                dict(type="selection", atMs=20, me=True, others=True, reason="user")
            )
            attempt = recorder._pending_sources["system"]
            recorder.stopping, recorder._stop_at_ms = True, 15
            admitted = recorder._admit("system", attempt, 10)
            assert not admitted, "Buffer before Stop was clamped to a track starting after Stop"
            assert "system" not in recorder._track_ids
    finally:
        recorder.stopping = False  # Undo the manually staged Stop before real teardown.
        close(recorder)


def test_native_eos_keeps_its_full_drain_budget_after_a_checkpoint_stall(tmp_path, monkeypatch):
    from gi.repository import GLib

    recorder = native_recorder.NativeRecorder()
    recorder.session = RecordingSession(tmp_path)
    recorder.session.add_track("microphone", "Me", "microphone", 48000, 1)
    recorder.session.append_native("microphone", bytes(960), 0)
    recorder.pipeline = object()
    recorder._branches = {"microphone": object()}
    recorder._track_ids = {"microphone": "microphone"}
    now, timers, eos = [0], [], []
    idle = queue.Queue()
    recorder._elapsed_ms = lambda _pipeline: 0
    monkeypatch.setattr(
        GLib, "timeout_add_seconds", lambda seconds, callback: timers.append((now[0], seconds, callback)) or 0
    )
    monkeypatch.setattr(GLib, "idle_add", lambda callback, *args: idle.put((callback, args)) or 0)
    monkeypatch.setattr(native_recorder, "request_eos", lambda *_: eos.append(now[0]))
    held, release = threading.Event(), threading.Event()

    def hold():
        with recorder._lock:
            held.set()
            assert release.wait(BOUND)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(BOUND)
        recorder.stop()
        now[0] = 9000  # Nine seconds of checkpoint stall, no wall-clock wait.
        release.set()
        holder.join(BOUND)
        callback, args = idle.get(timeout=BOUND)
        callback(*args)
        assert eos == [9000] and len(timers) == 1
        registered, seconds, _callback = timers[0]
        assert registered + seconds * 1000 - eos[0] == 10000, (
            "EOS inherited time already spent waiting for the writer lock"
        )
    finally:
        release.set()
        holder.join(BOUND)
        recorder._executor.shutdown(wait=True)
        recorder.pipeline = None
        recorder.session.finish()
