# SPDX-License-Identifier: GPL-3.0-or-later
"""Real offline GStreamer output; fakesink/appsink, never an audio device."""

import array
import math
import wave

import pytest
from playback_events import gated_sink, wait_for_playback

gi = pytest.importorskip("gi")
gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

Gst.init(None)
from cassini_talk.folder_player import FolderPlayer  # noqa: E402
from cassini_talk.library import CaptureTrack  # noqa: E402


def tone(path, frequency, seconds=2, rate=48000, channels=1):
    samples = array.array(
        "h",
        (
            round(4000 * math.sin(2 * math.pi * frequency * i / rate))
            for i in range(round(seconds * rate))
            for _channel in range(channels)
        ),
    )
    with wave.open(str(path), "wb") as stream:
        stream.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(samples.tobytes())
    return round(seconds * rate)


def capture(tracks, seek=None):
    sink = Gst.ElementFactory.make("appsink", None)
    sink.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=S16LE,layout=interleaved,rate=48000,channels=1"))
    sink.set_property("emit-signals", True)
    sink.set_property("sync", False)
    chunks, pts, errors = [], [], []

    def received(src):
        sample = src.emit("pull-sample")
        buffer = sample.get_buffer()
        chunks.append(buffer.extract_dup(0, buffer.get_size()))
        pts.append(buffer.pts)
        return Gst.FlowReturn.OK

    sink.connect("new-sample", received)
    player = FolderPlayer(audio_sink=sink)
    player.connect("error", lambda _p, message: errors.append(message))
    try:
        player.load_tracks(tracks)
        wait_for_playback(lambda: player._prerolled or errors, "preroll")
        assert not errors
        if seek is not None:
            player.seek(seek)
            wait_for_playback(lambda: player._pending_seek is None or errors, "seek completion")
        player.play()
        wait_for_playback(lambda: player._at_end or errors, "EOS")
        assert not errors
        result = array.array("h", b"".join(chunks))
        return result, pts, player.duration
    finally:
        player.shutdown()


def level(samples, start, stop, frequency):
    values = samples[round(start * 48000) : round(stop * 48000)]
    n = len(values)
    re = sum(v * math.cos(2 * math.pi * frequency * i / 48000) for i, v in enumerate(values))
    im = sum(v * math.sin(2 * math.pi * frequency * i / 48000) for i, v in enumerate(values))
    return 2 * math.hypot(re, im) / n


def test_two_sources_obey_offsets_and_global_seek(tmp_path):
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    frames = tone(a, 440)
    other = tone(b, 880, seconds=1)
    tracks = [CaptureTrack(a, frames, 48000, 0, True), CaptureTrack(b, other, 48000, 500, True)]
    samples, pts, duration = capture(tracks)
    assert duration == 2000
    assert abs(len(samples) - 96000) < 480
    assert level(samples, 0.1, 0.4, 440) > 3500
    assert level(samples, 0.1, 0.4, 880) < 50
    assert level(samples, 0.6, 1.3, 440) > 3500
    assert level(samples, 0.6, 1.3, 880) > 3500
    assert level(samples, 1.6, 1.9, 880) < 50
    samples, pts, duration = capture(tracks, seek=750)
    assert duration == 2000 and abs(len(samples) - 60000) < 480
    assert pts[0] >= 750 * Gst.MSECOND
    assert level(samples, 0.1, 0.5, 880) > 3500
    assert level(samples, 0.9, 1.1, 880) < 50


def test_unknown_offsets_are_not_aligned_as_zero(tmp_path):
    path = tmp_path / "unknown.wav"
    frames = tone(path, 440, seconds=0.1)
    player = FolderPlayer(audio_sink=Gst.ElementFactory.make("fakesink", None))
    try:
        with pytest.raises(ValueError, match="unknown start offset"):
            player.load_tracks([CaptureTrack(path, frames, 48000, None, True)])
        assert player.sources == []
    finally:
        player.shutdown()


def test_main_fixture_plays_and_seeks_without_decoding_the_whole_meeting(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    from cassini_talk.library import scan_library

    root = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, str(root / "ux/library-vectors/make.py"), str(tmp_path / "fixture")], check=True)
    meeting = next(m for m in scan_library(tmp_path / "fixture/main/root").meetings if m.title == "Budget review")
    assert FolderPlayer.can_play(meeting) and meeting.duration_ms == 3120000
    samples, pts, duration = capture(meeting.tracks, seek=3119000)
    assert duration == 3120000 and abs(len(samples) - 48000) < 480
    assert pts[0] >= 3119000 * Gst.MSECOND and max(map(abs, samples)) == 0


def test_sources_open_off_main_thread_and_resample(tmp_path, monkeypatch):
    import os
    import threading

    path = tmp_path / "8k.wav"
    frames = tone(path, 440, seconds=1, rate=8000)
    main = threading.get_ident()
    original = os.open
    threads = []

    def opened(filename, *args, **kwargs):
        if filename == path:
            threads.append(threading.get_ident())
            assert threads[-1] != main
        return original(filename, *args, **kwargs)

    monkeypatch.setattr(os, "open", opened)
    samples, _pts, duration = capture([CaptureTrack(path, frames, 8000, 100, True)])
    assert threads and duration == 1100
    assert abs(len(samples) - 52800) < 480
    assert level(samples, 0.2, 0.9, 440) > 3500
    assert max(map(abs, samples[:4000])) == 0


def test_missing_source_reports_bus_error_and_cleans_up(tmp_path):
    sink = Gst.ElementFactory.make("fakesink", None)
    player = FolderPlayer(audio_sink=sink)
    errors = []
    player.connect("error", lambda _p, message: errors.append(message))
    try:
        player.load_tracks([CaptureTrack(tmp_path / "missing.wav", 100, 8000, 0, True)])
        player.play()
        wait_for_playback(lambda: bool(errors), "the bus error")
        assert not player.playing
    finally:
        player.shutdown()
    assert player.sources == [] and player._pipeline is None


def test_mono_and_stereo_sources_with_different_rates_mix_together(tmp_path):
    a, b = tmp_path / "8k.wav", tmp_path / "44k-stereo.wav"
    frames = tone(a, 440, seconds=1, rate=8000)
    other = tone(b, 880, seconds=0.5, rate=44100, channels=2)
    samples, _pts, duration = capture(
        [CaptureTrack(a, frames, 8000, 0, True), CaptureTrack(b, other, 44100, 250, True, 2)]
    )
    assert duration == 1000 and abs(len(samples) - 48000) < 480
    assert level(samples, 0.3, 0.6, 440) > 3500 and level(samples, 0.3, 0.6, 880) > 3500
    assert level(samples, 0.8, 0.95, 880) < 50


def test_unloaded_and_rejected_folder_load_cannot_play_old_audio(tmp_path):
    player = FolderPlayer(audio_sink=Gst.ElementFactory.make("fakesink", None))
    errors = []
    player.connect("error", lambda _p, message: errors.append(message))
    try:
        player.play()
        assert errors and not player.playing and not player.loaded
        path = tmp_path / "valid.wav"
        frames = tone(path, 440, seconds=0.1)
        player.load_tracks([CaptureTrack(path, frames, 48000, 0, True)])
        assert player.loaded
        with pytest.raises(ValueError):
            player.load_tracks([CaptureTrack(path, frames, 48000, None, True)])
        player.play()
        assert not player.loaded and not player.playing and player._tick_id == 0
    finally:
        player.shutdown()


def test_folder_state_failure_does_not_mark_playing(tmp_path):
    path = tmp_path / "valid.wav"
    frames = tone(path, 440, seconds=0.1)
    player = FolderPlayer(audio_sink=Gst.ElementFactory.make("fakesink", None))
    errors = []
    player.connect("error", lambda _p, message: errors.append(message))
    try:
        player.load_tracks([CaptureTrack(path, frames, 48000, 0, True)])
        original = player._pipeline.set_state
        player._pipeline.set_state = lambda state: (
            Gst.StateChangeReturn.FAILURE if state == Gst.State.PLAYING else original(state)
        )
        player.play()  # The worker's failure reaches the main loop afterwards.
        wait_for_playback(lambda: bool(errors), "the failure report")
        assert not player.playing and player._tick_id == 0
    finally:
        player.shutdown()


def test_folder_shutdown_during_a_blocked_preroll_closes_sources_after_null(tmp_path):
    """D-1437 review: closing the window while the sink opens returns at once; the
    worker closes the PCM sources only once the pipeline no longer reads them."""
    from gi.repository import GLib

    path = tmp_path / "valid.wav"
    frames = tone(path, 440, seconds=0.1)
    sink = gated_sink()
    player = FolderPlayer(audio_sink=sink)
    try:
        player.load_tracks([CaptureTrack(path, frames, 48000, 0, True)], preroll=False)
        pipeline = player._pipeline
        closed = []
        for source in player.sources:
            source.close = lambda close=source.close: closed.append(sink.released.is_set()) or close()
        player.prepare()
        assert sink.entered.wait(5)
        returned = []
        GLib.idle_add(lambda: returned.append(player.shutdown() or not sink.released.is_set()) or GLib.SOURCE_REMOVE)
        wait_for_playback(lambda: returned, "shutdown to return")
        assert returned == [True] and closed == []
        assert player._pipeline is None and player.sources == []
        sink.gate.set()
        assert player.settle(5)
        assert closed == [True]
        assert pipeline.get_state(0)[1] == Gst.State.NULL
        assert sink.get_parent() is None  # Released, so a later load can add it.
    finally:
        sink.gate.set()
        player.shutdown()
        player.settle(5)


@pytest.mark.parametrize("kind", ["folder", "file"])
@pytest.mark.parametrize("end", [500, 12000])
def test_voice_sample_has_a_real_stop_boundary_and_normal_playback_recovers(tmp_path, kind, end):
    from cassini_talk.player import Player

    path = tmp_path / "voice.wav"
    frames = tone(path, 440, seconds=12)
    sink = Gst.ElementFactory.make("appsink", None)
    sink.set_property("emit-signals", True)
    sink.set_property("sync", False)
    sink.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=S16LE,layout=interleaved,rate=48000,channels=1"))
    samples = []

    def received(source):
        sample = source.emit("pull-sample")
        samples.append(sample.get_buffer().get_size() // 2)
        return Gst.FlowReturn.OK

    sink.connect("new-sample", received)
    player = FolderPlayer(audio_sink=sink) if kind == "folder" else Player()
    errors = []
    player.connect("error", lambda _p, error: errors.append(error))
    try:
        if kind == "folder":
            player.load_tracks([CaptureTrack(path, frames, 48000, 0, True)])
        else:
            player._pipeline.set_property("audio-sink", sink)
            player.load(path.as_uri(), 12000)
        wait_for_playback(lambda: player._prerolled or errors, "preroll")
        assert not errors
        assert player.play_range(200, end)
        wait_for_playback(lambda: player._at_end or errors, "EOS")
        stop = min(end, 10200)
        assert not errors and player.position == stop and not player.playing
        assert sum(samples) == (stop - 200) * 48, "Stop must bound actual output PCM, including the 10 s cap"
        player.clear_range()
        player.seek(0)
        samples.clear()
        player.play()
        wait_for_playback(lambda: player._at_end or errors, "EOS")
        assert not errors and player.position == 12000 and sum(samples) == 12000 * 48
    finally:
        player.shutdown()


@pytest.mark.parametrize("kind", ["folder", "file"])
def test_voice_sample_waits_for_preroll_and_does_not_play_if_seek_fails(tmp_path, monkeypatch, kind):
    from cassini_talk.player import Player

    path = tmp_path / "voice.wav"
    frames = tone(path, 440)
    sink = Gst.ElementFactory.make("fakesink", None)
    sink.set_property("sync", True)
    player = FolderPlayer(audio_sink=sink) if kind == "folder" else Player()
    errors = []
    player.connect("error", lambda _player, error: errors.append(error))
    try:
        assert not player.play_range(100, 500) and not player.playing
        if kind == "folder":
            player.load_tracks([CaptureTrack(path, frames, 48000, 0, True)])
        else:
            player._pipeline.set_property("audio-sink", sink)
            player.load(path.as_uri(), 2000)
        assert not player.play_range(100, 500), "A sample must wait until its start/end seek can be applied"
        wait_for_playback(lambda: player._prerolled or errors, "preroll")
        assert not errors
        monkeypatch.setattr(player._pipeline, "send_event", lambda *_args: False)
        assert not player.play_range(100, 500) and not player.playing
        assert player._range_end is None and len(errors) == 1
    finally:
        player.shutdown()


def test_rotated_spans_are_read_only_inside_their_d55_placement(tmp_path):
    np = pytest.importorskip("numpy")
    from dataclasses import replace
    from types import SimpleNamespace

    from cassini_talk.folder_player import PCMSource
    from cassini_talk.library_v2.mixdown import Mapping
    from cassini_talk.placement import frame

    # A 48 kHz span at 0, then a 16 kHz span at 1001.28125 ms: 48061.5 frames at 48 kHz
    # (D55: 48062) and 16020.5 at 16 kHz (16021, so 48063 at the span's own rate).
    first, second = tmp_path / "first.wav", tmp_path / "second.wav"
    spans = (
        CaptureTrack(first, tone(first, 440, seconds=0.5), 48000, 0, True, id="remote"),
        CaptureTrack(second, tone(second, 440, seconds=1, rate=16000), 16000, 1001.28125, True, id="remote"),
    )
    track = replace(spans[0], frames=sum(span.frames for span in spans), spans=spans)
    source = PCMSource(track)
    child = source.children[1]
    try:
        place = SimpleNamespace(info=SimpleNamespace(sample_rate=16000), start_ms=1001.28125, anchors=())
        assert child.end48 == Mapping(place).end(48000) == 48062 + 48000
        assert source.end_frame == child.end48
        start, end = frame(1001.28125, 48000), child.end48
        opened, original = [], child._open
        child._open = lambda: (opened.append(True), original())[1]

        def reads(cursor, count):
            opened.clear()
            data = np.frombuffer(source._mapped_data(cursor, count), dtype="<f4")
            return bool(opened), data

        # The block that ends where the span starts never opens it; the next one does.
        was_read, data = reads(start - 512, 512)
        assert not was_read and not np.any(data)
        was_read, data = reads(start, 512)
        assert was_read and 0 < np.flatnonzero(data)[0] < 4
        # Nor does the block that starts at its placed end.
        assert reads(end - 512, 512)[0] and not reads(end, 512)[0]
    finally:
        source.close()


def test_a_track_with_no_samples_neither_refuses_nor_joins_folder_playback(tmp_path):
    from types import SimpleNamespace

    # A declared source that never delivered PCM has no offset (recording_session sets it on
    # the first chunk). As on Mac (Meeting.canPlaySession), it is left out, not refused.
    path, empty = tmp_path / "mic.wav", tmp_path / "empty.wav"
    frames = tone(path, 440, seconds=0.5)
    tone(empty, 440, seconds=0)
    tracks = [CaptureTrack(path, frames, 48000, 250, True), CaptureTrack(empty, 0, 48000, None, True)]
    assert FolderPlayer.can_play(SimpleNamespace(tracks=tracks, lifecycle="saved"))
    samples, _pts, duration = capture(tracks)
    assert duration == 750 and level(samples, 0.3, 0.7, 440) > 3500
    # A track with samples and no offset still refuses the whole folder (D19).
    unknown = [CaptureTrack(path, frames, 48000, None, True), tracks[1]]
    assert not FolderPlayer.can_play(SimpleNamespace(tracks=unknown, lifecycle="saved"))
    assert not FolderPlayer.can_play(SimpleNamespace(tracks=tracks[1:], lifecycle="saved"))
    player = FolderPlayer(audio_sink=Gst.ElementFactory.make("fakesink", None))
    try:
        with pytest.raises(ValueError, match="No recording sources"):
            player.load_tracks(tracks[1:])
    finally:
        player.shutdown()
