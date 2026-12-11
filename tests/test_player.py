# SPDX-License-Identifier: GPL-3.0-or-later

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

Gst.init(None)

from cassini_talk.player import Player  # noqa: E402


def test_missing_element_is_named_instead_of_playing(monkeypatch):
    if Gst.ElementFactory.find("playbin") is None:
        pytest.skip("GStreamer playbin unavailable")
    player = Player()
    errors = []
    player.connect("error", lambda _player, text: errors.append(text))
    find = Gst.ElementFactory.find
    monkeypatch.setattr(Gst.ElementFactory, "find", lambda name: None if name == "wavparse" else find(name))
    player.load("file:///nonexistent/track-1.wav")
    assert len(errors) == 1
    assert errors[0].startswith("Missing GStreamer elements: wavparse. Install the GStreamer base and good plugins")
    assert not player._pipeline.get_property("uri")
    player.stop()


def needs_playbin():
    if Gst.ElementFactory.find("playbin") is None:
        pytest.skip("GStreamer playbin unavailable")


def test_failed_load_forgets_the_previous_file_and_play_refuses(monkeypatch):
    needs_playbin()
    player = Player()
    errors = []
    player.connect("error", lambda _player, text: errors.append(text))
    player.load("file:///nonexistent/earlier.opus", 5000)
    assert player.loaded
    find = Gst.ElementFactory.find
    monkeypatch.setattr(Gst.ElementFactory, "find", lambda name: None if name == "wavparse" else find(name))
    player.load("file:///nonexistent/track-1.wav", 7000)
    assert len(errors) == 1
    assert not player.loaded
    assert not player._pipeline.get_property("uri")
    assert player.duration == 0
    assert player._pipeline.get_state(0)[1] == Gst.State.NULL

    player.play()
    assert errors == [errors[0], errors[0]]
    assert not player.playing
    assert player._tick_id == 0
    assert player._pipeline.get_state(0)[1] == Gst.State.NULL
    player.toggle()
    assert len(errors) == 3
    assert not player.playing
    player.shutdown()


def test_play_before_any_load_reports_an_error():
    needs_playbin()
    player = Player()
    errors = []
    player.connect("error", lambda _player, text: errors.append(text))
    player.play()
    assert len(errors) == 1
    assert not player.playing
    assert player._tick_id == 0
    player.shutdown()


def test_play_state_change_failure_is_an_error_not_a_phantom_playing_state():
    needs_playbin()
    player = Player()
    errors = []
    player.connect("error", lambda _player, text: errors.append(text))
    # The source cannot open a missing file, so the pipeline refuses to start.
    player.load("file:///nonexistent/missing.opus")
    errors.clear()
    player.play()
    assert len(errors) == 1
    assert errors[0]
    assert not player.playing
    assert player._tick_id == 0
    assert player._pipeline.get_state(0)[1] == Gst.State.NULL
    player.shutdown()


def _wav(path, ms=300):
    import wave

    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\0\0" * (16 * ms))
    return path.as_uri()


def test_deferred_preroll_leaves_the_pipeline_stopped_until_prepare(tmp_path):
    """D-1437: opening a page must not open the audio sink in the same main-loop turn."""
    needs_playbin()
    player = Player()
    player._pipeline.set_property("audio-sink", Gst.ElementFactory.make("fakesink", None))
    player.load(_wav(tmp_path / "a.wav"), 300, preroll=False)
    assert player.loaded
    assert player._pipeline.get_state(0)[1] == Gst.State.NULL
    assert player._pipeline.get_state(0)[2] == Gst.State.VOID_PENDING
    assert player.seek(100)  # A seek before the preroll waits for it.
    assert player.prepare() is True
    assert player.prepare() is False  # Once.
    assert player._pipeline.get_state(5 * Gst.SECOND)[1] == Gst.State.PAUSED
    player.shutdown()


def test_play_pause_and_stop_supersede_a_deferred_preroll(tmp_path):
    needs_playbin()
    player = Player()
    player._pipeline.set_property("audio-sink", Gst.ElementFactory.make("fakesink", None))
    uri = _wav(tmp_path / "a.wav")
    player.load(uri, 300, preroll=False)
    player.pause()
    assert player.prepare() is False
    assert player._pipeline.get_state(5 * Gst.SECOND)[1] == Gst.State.PAUSED
    player.load(uri, 300, preroll=False)  # load() stops first.
    player.stop()
    assert player.prepare() is False
    assert player._pipeline.get_state(0)[1] == Gst.State.NULL
    player.load(uri, 300)
    assert player.prepare() is False  # Nothing was deferred.
    player.shutdown()
