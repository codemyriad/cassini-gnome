# SPDX-License-Identifier: GPL-3.0-or-later

import threading
import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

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
    started = player.prepare()
    assert started is not None
    assert player.prepare() is None  # Once.
    assert started.result(5) is True
    assert player._pipeline.get_state(5 * Gst.SECOND)[1] == Gst.State.PAUSED
    player.shutdown()


def test_play_pause_and_stop_supersede_a_deferred_preroll(tmp_path):
    needs_playbin()
    player = Player()
    player._pipeline.set_property("audio-sink", Gst.ElementFactory.make("fakesink", None))
    uri = _wav(tmp_path / "a.wav")
    player.load(uri, 300, preroll=False)
    player.pause()
    assert player.prepare() is None
    assert player._pipeline.get_state(5 * Gst.SECOND)[1] == Gst.State.PAUSED
    player.load(uri, 300, preroll=False)  # load() stops first.
    player.stop()
    assert player.prepare() is None
    assert player._pipeline.get_state(0)[1] == Gst.State.NULL
    player.load(uri, 300)
    assert player.prepare() is None  # Nothing was deferred.
    player.shutdown()


class _GatedSink(Gst.Bin):
    """An audio sink whose NULL -> READY (opening the device) waits for *gate*."""

    __gtype_name__ = "CassiniTestGatedSink"

    def __init__(self):
        super().__init__()
        self.entered = threading.Event()
        self.gate = threading.Event()
        self.opened_on = None
        sink = Gst.ElementFactory.make("fakesink", None)
        sink.set_property("sync", False)
        self.add(sink)
        self.add_pad(Gst.GhostPad.new("sink", sink.get_static_pad("sink")))

    def do_change_state(self, transition):
        if transition == Gst.StateChange.NULL_TO_READY:
            self.opened_on = threading.current_thread().name
            self.entered.set()
            self.gate.wait(10)
        return Gst.Bin.do_change_state(self, transition)


@pytest.fixture
def gated_player():
    player = Player()
    sink = _GatedSink()
    player._pipeline.set_property("audio-sink", sink)
    yield player, sink
    sink.gate.set()  # Never leave the shared preroll worker blocked for the next test.


def _iterate_until(predicate, timeout=5):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        context.iteration(False)
        time.sleep(0.005)
    return predicate()


def test_a_blocked_deferred_preroll_leaves_the_main_loop_dispatching(tmp_path, gated_player):
    """D-1437 review: a slow audio sink must not freeze GTK after a recording stops."""
    needs_playbin()
    player, sink = gated_player
    player.load(_wav(tmp_path / "a.wav"), 300, preroll=False)
    started = player.prepare()  # Returns at once, with the sink still blocked.
    assert sink.entered.wait(5)
    assert sink.opened_on == "ct-preroll"
    ticks, idles = [], []
    GLib.timeout_add(10, lambda: ticks.append(1) or len(ticks) < 5)
    GLib.idle_add(lambda: idles.append(1) and False)
    assert _iterate_until(lambda: len(ticks) == 5 and idles), "the main loop stopped dispatching during the preroll"
    assert not started.done()
    assert not player._prerolled
    sink.gate.set()
    assert started.result(5) is True
    # ASYNC_DONE reaches the player through the bus watch on the main loop.
    assert _iterate_until(lambda: player._prerolled)
    assert player._pipeline.get_state(5 * Gst.SECOND)[1] == Gst.State.PAUSED
    player.shutdown()


def test_a_stop_before_the_preroll_worker_runs_supersedes_it(tmp_path, gated_player):
    needs_playbin()
    from cassini_talk import player as player_module

    player, sink = gated_player
    player.load(_wav(tmp_path / "a.wav"), 300, preroll=False)
    hold = threading.Event()
    busy = player_module._PREROLL.submit(hold.wait, 5)  # Keeps the preroll queued.
    started = player.prepare()
    player.stop()
    hold.set()
    assert busy.result(5) is True
    assert started.result(5) is False
    assert not sink.entered.is_set()
    assert player._pipeline.get_state(0)[1] == Gst.State.NULL
    assert not player._prerolled
    player.shutdown()


def test_play_during_a_blocked_preroll_waits_for_it_then_plays(tmp_path, gated_player):
    needs_playbin()
    player, sink = gated_player
    player.load(_wav(tmp_path / "a.wav"), 300, preroll=False)
    started = player.prepare()
    assert sink.entered.wait(5)
    played = threading.Event()

    def press_play():
        player.play()
        played.set()

    worker = threading.Thread(target=press_play)  # Stands in for the GTK thread here.
    worker.start()
    assert not played.wait(0.2)  # Serialized behind the preroll, not racing it.
    sink.gate.set()
    assert started.result(5) is True
    worker.join(5)
    assert played.is_set() and player.playing
    assert player._pipeline.get_state(5 * Gst.SECOND)[1] in (Gst.State.PAUSED, Gst.State.PLAYING)
    player.shutdown()
