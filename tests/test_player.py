# SPDX-License-Identifier: GPL-3.0-or-later

import threading

import pytest
from playback_events import gated_sink

gi = pytest.importorskip("gi")
gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

Gst.init(None)

from cassini_talk.player import Player  # noqa: E402


def until(predicate, what, timeout_s=10):
    """Run the main loop until *predicate*; the timeout only bounds a broken test."""
    context = GLib.MainContext.default()
    expired = []
    source = GLib.timeout_add(timeout_s * 1000, lambda: expired.append(True) or GLib.SOURCE_REMOVE)
    try:
        while not predicate():
            assert not expired, f"timed out waiting for {what}"
            context.iteration(True)
    finally:
        if not expired:
            GLib.source_remove(source)


def drain():
    """Dispatch whatever the main loop has ready, such as failure reports from the worker."""
    context = GLib.MainContext.default()
    while context.iteration(False):
        pass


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
    assert player.settle(5)  # The worker clears the uri after taking the pipeline to NULL.
    drain()  # The first file's failed preroll was superseded: no second report.
    assert len(errors) == 1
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
    until(lambda: errors, "the failed preroll's report")
    assert player.settle(5)
    drain()
    errors.clear()
    player.play()  # Returns at once; the worker's failure stops it on the main loop.
    until(lambda: errors, "the failed play's report")
    assert player.settle(5)
    drain()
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
    assert player.settle(5)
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
    assert player.settle(5)
    assert player._pipeline.get_state(5 * Gst.SECOND)[1] == Gst.State.PAUSED
    player.load(uri, 300, preroll=False)  # load() stops first.
    player.stop()
    assert player.prepare() is None
    assert player.settle(5)
    assert player._pipeline.get_state(0)[1] == Gst.State.NULL
    player.load(uri, 300)
    assert player.prepare() is None  # Nothing was deferred.
    player.shutdown()


@pytest.fixture
def gated_player():
    needs_playbin()
    player = Player()
    sink = gated_sink()
    player._pipeline.set_property("audio-sink", sink)
    yield player, sink
    sink.gate.set()  # Never leave the player's worker blocked.
    player.settle(5)


def _on_main_loop(callback):
    """Run *callback* from a main-loop dispatch, as a button handler runs; return what it returned."""
    returned = []
    GLib.idle_add(lambda: returned.append(callback()) or GLib.SOURCE_REMOVE)
    until(lambda: returned, "the main-loop callback to return")
    return returned[0]


def test_a_blocked_deferred_preroll_leaves_the_main_loop_dispatching(tmp_path, gated_player):
    """D-1437 review: a slow audio sink must not freeze GTK after a recording stops."""
    player, sink = gated_player
    player.load(_wav(tmp_path / "a.wav"), 300, preroll=False)
    started = player.prepare()  # Returns at once, with the sink still blocked.
    assert sink.entered.wait(5)
    assert sink.opened_on == "ct-player"
    ticks = []
    GLib.timeout_add(10, lambda: ticks.append(1) or len(ticks) < 5)
    until(lambda: len(ticks) == 5, "timeouts while the sink is opening")
    assert not sink.released.is_set() and not started.done()
    assert not player._prerolled
    sink.gate.set()
    assert started.result(5) is True
    # ASYNC_DONE reaches the player through the bus watch on the main loop.
    until(lambda: player._prerolled, "ASYNC_DONE")
    assert player.settle(5)
    assert player._pipeline.get_state(5 * Gst.SECOND)[1] == Gst.State.PAUSED
    player.shutdown()


def test_a_stop_before_the_preroll_worker_runs_supersedes_it(tmp_path, gated_player):
    player, sink = gated_player
    player.load(_wav(tmp_path / "a.wav"), 300, preroll=False)
    hold = threading.Event()
    busy = player._queue(hold.wait, 5)  # Keeps the preroll queued.
    started = player.prepare()
    player.stop()
    hold.set()
    assert busy.result(5) is True
    assert started.result(5) is False
    assert player.settle(5)
    assert not sink.entered.is_set()
    assert player._pipeline.get_state(0)[1] == Gst.State.NULL
    assert not player._prerolled
    player.shutdown()


def test_play_during_a_blocked_preroll_returns_at_once_then_plays(tmp_path, gated_player):
    """D-1437 review: clicking Play while the sink is opening must not freeze GTK."""
    player, sink = gated_player
    player.load(_wav(tmp_path / "a.wav"), 300, preroll=False)
    started = player.prepare()
    assert sink.entered.wait(5)
    # Play's handler runs and returns on the main loop while the sink is still opening.
    assert _on_main_loop(lambda: player.play() or not sink.released.is_set())
    assert player.playing and not player._prerolled and not started.done()
    ticks = []
    GLib.timeout_add(10, lambda: ticks.append(1) or len(ticks) < 5)
    until(lambda: len(ticks) == 5, "timeouts after Play")
    assert not sink.released.is_set()
    sink.gate.set()
    assert started.result(5) is True
    until(lambda: player._prerolled, "ASYNC_DONE")
    assert player.settle(5)
    assert player.playing
    assert player._pipeline.get_state(5 * Gst.SECOND)[1] == Gst.State.PLAYING
    player.shutdown()


def test_switching_meetings_and_closing_during_a_blocked_preroll_return_at_once(tmp_path, gated_player):
    """D-1437 review: load() and shutdown() wait for nothing; the worker applies them in order."""
    player, sink = gated_player
    errors = []
    player.connect("error", lambda _player, text: errors.append(text))
    player.load(_wav(tmp_path / "a.wav"), 300, preroll=False)
    started = player.prepare()
    assert sink.entered.wait(5)
    other = _wav(tmp_path / "b.wav")
    assert _on_main_loop(lambda: player.load(other, 300, preroll=False) or not sink.released.is_set())
    assert player.prepare() is not None  # The next meeting's preroll queues behind the open sink.
    assert _on_main_loop(lambda: player.shutdown() or not sink.released.is_set())
    assert not started.done()
    sink.gate.set()
    assert player.settle(5)
    drain()
    assert player._pipeline.get_property("uri") == other
    assert player._pipeline.get_state(0)[1] == Gst.State.NULL  # shutdown superseded the queued preroll.
    assert not player.playing and not errors
