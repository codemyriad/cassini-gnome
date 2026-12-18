# SPDX-License-Identifier: GPL-3.0-or-later
"""Fresh direct-open facts must join the cache used by activity reprojection."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

gi = pytest.importorskip("gi")
try:
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
except ValueError:
    pytest.skip("GTK/Adwaita window integration runs in distro jobs", allow_module_level=True)
from zirmeto.library import LibrarySnapshot, Meeting  # noqa: E402
from zirmeto.library_window import LibraryWindow  # noqa: E402


def meeting(directory, title, instant):
    return Meeting(id=directory.name, directory=directory, title=title, started_at_ms=instant, duration_ms=1000)


def test_details_reloads_if_the_published_file_changed_during_the_read(tmp_path, monkeypatch):
    from queue import Queue

    from zirmeto import capture_details_dialog as details

    current = replace(meeting(tmp_path / "Recording-a", "Title", 1000), published_key=(1,))
    callbacks = Queue()
    monkeypatch.setattr(details, "GLib", SimpleNamespace(idle_add=lambda *args: callbacks.put(args)))
    monkeypatch.setattr(details, "read_details", lambda _: "report from the previous file")

    class Dialog:
        busy = closed = refreshed = False
        report = None
        copy_button = SimpleNamespace(set_sensitive=lambda _: pytest.fail("Stale report reached Copy details"))
        _loaded = details.RecordingDetailsDialog._loaded

        def _current(self):
            return current

        def refresh(self):
            self.refreshed = True

    dialog = Dialog()
    details.RecordingDetailsDialog.refresh(dialog)
    loaded, *args = callbacks.get(timeout=5)
    current = replace(current, published_key=(2,))
    loaded(*args)
    assert dialog.refreshed and dialog.report is None


@pytest.mark.parametrize("already_scanned", [True, False])
def test_fresh_open_updates_raw_cache_without_discarding_other_library_facts(tmp_path, already_scanned):
    old = meeting(tmp_path / "Recording-a", "Old editable title", 1000)
    unrelated = meeting(tmp_path / "Recording-b", "Another meeting", 2000)
    raw = LibrarySnapshot(
        meetings=(unrelated, old) if already_scanned else (unrelated,),
        directories=(unrelated.directory, old.directory) if already_scanned else (unrelated.directory,),
        diagnostics=("retained scan diagnostic",),
    )
    observed = []
    window = SimpleNamespace(_source_snapshot=raw, snapshot=raw, _updated=observed.append)
    fresh = replace(old, title="New direct-open title", metadata_editable=False)
    LibraryWindow._library_loaded(window, fresh)
    assert window._source_snapshot is observed[0]
    assert window._source_snapshot.meetings == (unrelated, fresh)
    assert window._source_snapshot.meetings[1] is fresh
    assert set(window._source_snapshot.directories) == {old.directory, unrelated.directory}
    assert window._source_snapshot.diagnostics == raw.diagnostics
    assert raw.meetings == ((unrelated, old) if already_scanned else (unrelated,))


def test_direct_open_before_first_scan_does_not_need_an_existing_cache(tmp_path):
    fresh = meeting(tmp_path / "Recording-new", "Opened before scan", 1000)
    window = SimpleNamespace(_source_snapshot=None, snapshot=None, _updated=lambda _snapshot: None)
    LibraryWindow._library_loaded(window, fresh)
    assert window._source_snapshot.meetings == (fresh,)
    assert window._source_snapshot.directories == (fresh.directory,)


@pytest.mark.parametrize("already_scanned", [True, False])
@pytest.mark.parametrize("collection", [False, True])
def test_real_direct_open_survives_an_unrelated_incremental_monitor_scan(
    tmp_path, monkeypatch, already_scanned, collection
):
    import json

    from gi.repository import Gio, GLib
    from test_library import capture, write_metadata

    from zirmeto.library_monitor import LibraryMonitor
    from zirmeto.meeting_store import atomic_json

    root = tmp_path / "Library"
    monkeypatch.setenv("ZIRMETO_LIBRARY_DIR", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    target, other = capture(root), capture(root)
    write_metadata(target.directory, title="Old title", titleSource="user")
    activity = {target.manifest["id"]: "saving"}
    monitor = LibraryMonitor(
        lambda _snapshot: None, None if collection else root, capture_activity=lambda: activity, debounce_ms=0
    )
    original = monitor.scanner.scan(changed_directories=None if already_scanned else {other.directory})
    delivered, opened, increments = [], [], []
    window = SimpleNamespace(
        monitor=monitor, _source_snapshot=original, snapshot=original, _opening_files=0, meeting_page=None
    )
    window.get_application = lambda: SimpleNamespace(meeting_trash=SimpleNamespace(scanned=lambda *_: None))

    def updated(snapshot):
        window.snapshot = snapshot
        delivered.append(snapshot)

    window._updated = updated
    window.open_meeting = lambda model, **_kwargs: opened.append(model)
    window.toast = lambda message: pytest.fail(message)
    for name in ("_library_loaded", "_library_scanned", "_opened_file"):
        setattr(window, name, getattr(LibraryWindow, name).__get__(window))
    monitor.callback = window._library_scanned

    def dispatch_until(predicate):
        expired = []
        timer = GLib.timeout_add_seconds(5, lambda: expired.append(True) or False)
        try:
            while not predicate():
                assert not expired, "the actual monitor/open completion did not arrive"
                GLib.MainContext.default().iteration(True)
        finally:
            if not expired:
                GLib.source_remove(timer)

    try:
        # Real disk observations, including the reader's future-version
        # read-only rule; no in-memory replacement or injected Future.
        metadata = json.loads((target.directory / "meeting.json").read_text())
        atomic_json(target.directory / "meeting.json", dict(metadata, version=2))
        manifest = json.loads((target.directory / "session.json").read_text())
        atomic_json(target.directory / "session.json", dict(manifest, title="Fresh disk title"))
        LibraryWindow.open_file(window, Gio.File.new_for_path(str(target.directory / "session.json")))
        dispatch_until(lambda: window._opening_files == 0)
        assert len(opened) == 1 and opened[0].title == "Fresh disk title"
        assert not opened[0].metadata_editable
        dispatch_until(
            lambda: (
                monitor._future is None
                and not monitor._timer
                and not monitor._pending_dirs
                and not monitor._pending_full
            )
        )
        scan = monitor.scanner.scan

        def observed(**kwargs):
            snapshot = scan(**kwargs)
            if kwargs.get("changed_directories") == {other.directory}:
                increments.append(snapshot)
            return snapshot

        monkeypatch.setattr(monitor.scanner, "scan", observed)
        monitor.refresh({other.directory})
        dispatch_until(lambda: increments and monitor._future is None)
        (retained,) = [row for row in increments[0].meetings if row.id == target.manifest["id"]]
        assert retained.title == "Fresh disk title" and not retained.metadata_editable
        assert retained.lifecycle == "saving", "the direct load must use current capture activity"
        assert target.directory in monitor._directories
        assert next(row for row in delivered[-1].meetings if row.id == retained.id).title == retained.title
    finally:
        monitor.close()


def test_stop_updates_live_row_in_place_without_rebuilding_unrelated_5000_rows(tmp_path):
    """Pressing Stop on a 5,001-meeting Library must update only the stopped
    meeting's row in place and retain all 5,000 cached unrelated rows."""
    from datetime import UTC

    class FakeWidget:
        def __init__(self, visible=True):
            self.visible = visible
            self.child = None
            self.children = []
            self.selected_row = None

        def set_visible(self, v):
            self.visible = v

        def get_label(self):
            return getattr(self, "label", "")

        def set_label(self, value):
            self.label = value

        def set_visible_child_name(self, name):
            self.visible_name = name

        def get_visible_child_name(self):
            return getattr(self, "visible_name", "library")

        def set_spinning(self, _v):
            pass

        def handler_block(self, _h):
            pass

        def handler_unblock(self, _h):
            pass

        def remove_all(self):
            self.children.clear()

        def append(self, item):
            self.children.append(item)

        def insert(self, item, index):
            self.children.insert(index, item)

        def remove(self, item):
            self.children.remove(item)

        def select_row(self, row):
            self.selected_row = row

        def get_row_at_index(self, idx):
            return self.children[idx]

        def get_selected_row(self):
            return self.selected_row

        def set_child(self, c):
            self.child = c

        def get_child(self):
            return self.child

    live_id = "00000000-0000-4000-8000-000000005001"
    live = Meeting(
        id=live_id,
        directory=tmp_path / f"Recording-{live_id}",
        title="Live browser call",
        started_at_ms=1_793_107_000_000,
        duration_ms=42_000,
        lifecycle="recording",
        capture_source="chromium",
        has_audio=True,
    )
    saved = tuple(
        Meeting(
            id=f"00000000-0000-4000-8000-{i:012d}",
            directory=tmp_path / f"Recording-00000000-0000-4000-8000-{i:012d}",
            title=f"Saved meeting {i}",
            started_at_ms=1_793_106_000_000 - i * 60_000,
            duration_ms=600_000,
            lifecycle="saved",
            has_audio=True,
            quote_line="“Synthetic quote.”",
        )
        for i in range(5000)
    )
    source_snapshot = LibrarySnapshot(meetings=(live, *saved))

    app = SimpleNamespace(
        library_recovery=None,
        meeting_trash=SimpleNamespace(project=lambda snap: snap, hides=lambda _d: False, allowed=lambda *_: False),
        observe_library=lambda *_args: None,
        comfort=SimpleNamespace(elapsed=lambda _m: 42_000),
        _quitting=False,
        library_relocator=None,
    )
    row_builds, row_fills = [], []
    window = SimpleNamespace(
        get_application=lambda: app,
        now_ms=1_793_107_080_000,
        tz=UTC,
        _fixed_now=None,
        _activity={live_id: "recording"},
        _source_snapshot=source_snapshot,
        snapshot=None,
        _observed_phases=None,
        _loaded_key=None,
        _loaded_directory=None,
        _attempted_audio=None,
        _external_meeting=False,
        search_page=None,
        recording_page=None,
        meeting_page=None,
        export_dialog=None,
        zip_export_dialog=None,
        rename_dialog=None,
        set_date_dialog=None,
        _pending_recording=None,
        _pending_selection=None,
        _opening_files=0,
        _active_imports={},
        _import_row_widgets=[],
        _rendered_imports=(),
        _list_signature=None,
        _row_by_key={},
        _rows_layout=None,
        _group_layout_key=None,
        _rows_tz=None,
        _live_badges={},
        selected=None,
        _selection_handler=1,
        _focused_editors=set(),
        privacy_footer=FakeWidget(),
        privacy_line=FakeWidget(),
        received_hint=FakeWidget(),
        root_box=FakeWidget(),
        rows=FakeWidget(),
        loading=FakeWidget(),
        open_pending_recording=lambda: False,
        lookup_action=lambda _name: None,
        _update_live=lambda: None,
        _selected=lambda _rows, row: setattr(window, "selected", getattr(row, "meeting", None)),
    )
    for name in (
        "_project_activity",
        "_refresh_export",
        "_row_signature",
        "_updated",
        "_privacy_markup",
        "_begin_import_entries",
        "_finish_import_entries",
    ):
        setattr(window, name, getattr(LibraryWindow, name).__get__(window))

    def fake_fill(row, m, sig=None):
        row_fills.append(m.key)
        row.meeting = m
        row._row_signature = window._row_signature(m) if sig is None else sig
        row.set_child((m.key, m.lifecycle))

    def fake_row(m):
        row_builds.append(m.key)
        r = FakeWidget()
        fake_fill(r, m)
        return r

    import_row_builds = []

    def fake_importing_row(stem, filename, started_ms):
        import_row_builds.append((stem, filename, started_ms))
        r = FakeWidget()
        r.set_child(("importing", stem, filename))
        return r

    window._day_heading = lambda _title: FakeWidget()
    window._importing_row = fake_importing_row
    window._fill_row = fake_fill
    window._row = fake_row

    # Initial load builds 5,001 rows once:
    window._updated(source_snapshot)
    assert len(row_builds) == 5001
    unrelated_rows = [window._row_by_key[m.key] for m in saved]
    unrelated_children = [r.get_child() for r in unrelated_rows]
    live_row = window._row_by_key[live.key]

    # Pressing Stop transitions activity to 'saving' — zero unrelated rows may rebuild:
    row_builds.clear()
    row_fills.clear()
    window._activity = {live_id: "saving"}
    window._updated(source_snapshot)

    assert row_builds == [], "Stop must never rebuild cached rows via _row()"
    assert row_fills == [live.key], "Stop must update only the stopped meeting's row"
    assert window._row_by_key[live.key] is live_row
    assert live_row.meeting.lifecycle == "saving"
    assert [window._row_by_key[m.key] for m in saved] == unrelated_rows
    assert [r.get_child() for r in unrelated_rows] == unrelated_children

    # Subsequent fresh scan with identical 5,000 unrelated rows also retains every cached row:
    row_fills.clear()
    fresh_saved = tuple(replace(m) for m in saved)
    saved_live = replace(live, lifecycle="saved")
    steady_snapshot = LibrarySnapshot(meetings=(saved_live, *fresh_saved))
    window._updated(steady_snapshot)
    assert row_builds == []
    assert row_fills == [live.key]
    assert [window._row_by_key[m.key] for m in saved] == unrelated_rows
    assert [r.get_child() for r in unrelated_rows] == unrelated_children

    # Import start, mid-import refresh, and cancellation preserve all 5,001 meeting row widgets:
    row_fills.clear()
    window._source_snapshot = steady_snapshot
    cancelled_token = object()
    window._begin_import_entries(cancelled_token, (str(tmp_path / "cancelled-note.opus"),))
    assert len(import_row_builds) == 1
    assert window.rows.children[1].get_child() == ("importing", "cancelled-note", "cancelled-note.opus")
    assert row_builds == [] and row_fills == []
    assert window._row_by_key[live.key] is live_row
    assert [window._row_by_key[m.key] for m in saved] == unrelated_rows

    window._updated(steady_snapshot)
    assert row_builds == [] and row_fills == []
    assert len(import_row_builds) == 1

    window._finish_import_entries(cancelled_token)
    assert all(not (isinstance(w.get_child(), tuple) and w.get_child()[0] == "importing") for w in window.rows.children)
    assert row_builds == [] and row_fills == []
    assert window._row_by_key[live.key] is live_row
    assert [window._row_by_key[m.key] for m in saved] == unrelated_rows

    # Import start + completion selecting an existing meeting (dedupe) rebuilds 0 rows:
    dedupe_token = object()
    window._begin_import_entries(dedupe_token, (str(tmp_path / "dedupe.opus"),))
    assert row_builds == [] and row_fills == []
    window._finish_import_entries(dedupe_token)
    window._pending_selection = saved[10].key
    window._updated(steady_snapshot)
    assert row_builds == [] and row_fills == []
    assert window.rows.get_selected_row() is unrelated_rows[10]
    assert [window._row_by_key[m.key] for m in saved] == unrelated_rows

    # Import start + completion adding a brand-new 5,002nd meeting builds ONLY the 1 new row
    # and preserves widget identity of all 5,001 existing meeting rows:
    complete_token = object()
    window._begin_import_entries(complete_token, (str(tmp_path / "fresh-import.opus"),))
    assert row_builds == [] and row_fills == []
    imported = Meeting(
        id="00000000-0000-4000-8000-000000009999",
        directory=tmp_path / "Received-00000000-0000-4000-8000-000000009999",
        title="fresh-import",
        started_at_ms=1_793_107_050_000,
        duration_ms=120_000,
        lifecycle="saved",
        origin="received",
        has_audio=True,
    )
    window._finish_import_entries(complete_token)
    window._pending_selection = imported.key
    window._updated(LibrarySnapshot(meetings=(imported, saved_live, *fresh_saved)))
    assert row_builds == [imported.key], "Import completion must build only the newly imported meeting row"
    assert row_fills == [imported.key], "Existing 5,001 rows must not be refilled on import completion"
    assert window._row_by_key[live.key] is live_row
    assert [window._row_by_key[m.key] for m in saved] == unrelated_rows
    assert [r.get_child() for r in unrelated_rows] == unrelated_children
    assert window.rows.get_selected_row() is window._row_by_key[imported.key]


def test_drag_and_drop_extensionless_validation_is_async_cached_and_discards_stale_completions(tmp_path, monkeypatch):
    """Extensionless drag/drop validation must never call Path.is_dir() synchronously on
    GTK's main thread, must keep the main loop responsive while pending, cache per drag,
    and discard stale completions."""
    from pathlib import Path

    from gi.repository import Gdk, Gio, GLib

    def forbid_sync_is_dir(_self):
        raise AssertionError("Path.is_dir() must never run synchronously on GTK main thread")

    monkeypatch.setattr(Path, "is_dir", forbid_sync_is_dir)

    pending_probes = []
    opened_batches = []
    states = []

    def fake_probe(gfile, cancellable, callback):
        pending_probes.append((gfile.get_path(), cancellable, callback))

    def fake_set_drop_state(state, bad_file=None, *, sticky_error=False):
        window._drop_state = (state, bad_file)
        states.append((state, bad_file, sticky_error))

    class FakeTarget:
        def __init__(self, paths):
            self._value = Gdk.FileList.new_from_array([Gio.File.new_for_path(p) for p in paths])

        def get_value(self):
            return self._value

    window = SimpleNamespace(
        _drag_active=False,
        _drag_generation=0,
        _drag_cancellable=None,
        _drag_dir_cache={},
        _drag_inflight=set(),
        _active_drag_files=(),
        _drop_validation_gen=0,
        _drop_validation_cancellable=None,
        _drop_state=("rest", None),
        _drop_error_timer=0,
        search_page=None,
        monitor=SimpleNamespace(_closed=False),
        drop_frame=object(),
        root_box=SimpleNamespace(get_visible_child_name=lambda: "library"),
        _point_in_drop_list=lambda x, y: x >= 10,
        _probe_is_dir_async=fake_probe,
        _set_drop_state=fake_set_drop_state,
        open_files=lambda files: opened_batches.append(tuple(f.get_path() for f in files)),
        toast=lambda _msg: None,
    )
    for name in (
        "_reset_drag_session",
        "_cancel_drop_validation",
        "_evaluate_drag_files",
        "_drag_bad_file",
        "_drag_enter",
        "_drag_motion",
        "_drag_value_changed",
        "_drag_leave",
        "_show_rejected_drop",
        "_validate_dropped_files_async",
        "_drop_files",
    ):
        setattr(window, name, getattr(LibraryWindow, name).__get__(window))
    window._classify_drop_file_sync = LibraryWindow._classify_drop_file_sync

    # 1. Drag an extensionless item over the list; validation stays pending without blocking GLib:
    stalled_path = str(tmp_path / "stalled-mount-item")
    drag1 = FakeTarget([stalled_path])
    assert window._drag_enter(drag1, 20, 20) == Gdk.DragAction.COPY
    assert window._drop_state == ("over", None)
    assert len(pending_probes) == 1

    # Main loop dispatches events responsively while probe #1 is blocked, and repeated
    # pointer motions do not spawn duplicate probes:
    heartbeat = []
    GLib.idle_add(lambda: (heartbeat.append("responsive"), GLib.SOURCE_REMOVE)[1])
    ctx = GLib.MainContext.default()
    while ctx.pending():
        ctx.iteration(False)
    assert heartbeat == ["responsive"]

    for dx in (22, 25, 30):
        window._drag_motion(drag1, dx, 20)
    assert len(pending_probes) == 1, "In-flight extensionless validation must not repeat per motion event"

    # 2. Leaving the drag cancels & invalidates the pending probe; late completion is discarded:
    _path1, cancel1, cb1 = pending_probes.pop()
    window._drag_leave()
    assert cancel1.is_cancelled()
    assert window._drop_state == ("rest", None)
    cb1(False)
    assert window._drop_state == ("rest", None)
    assert window._drag_dir_cache == {}

    # 3. New drag resolves as non-directory -> flips to error and caches result across motions:
    bad_extless = str(tmp_path / "plain-binary-blob")
    drag2 = FakeTarget([bad_extless])
    window._drag_enter(drag2, 20, 20)
    assert len(pending_probes) == 1
    assert window._drop_state == ("over", None)
    _path2, _cancel2, cb2 = pending_probes.pop()
    cb2(False)
    assert window._drop_state == ("error", "plain-binary-blob")
    window._drag_motion(drag2, 24, 24)
    window._drag_motion(drag2, 28, 28)
    assert pending_probes == [], "Resolved per-drag file-type result must be cached"
    assert window._drop_state == ("error", "plain-binary-blob")

    # Dropping while already cached as non-directory rejects immediately with sticky_error=True:
    assert not window._drop_files(None, drag2.get_value(), 28, 28)
    assert states[-1] == ("error", "plain-binary-blob", True)
    assert opened_batches == []

    # 4. Direct drop of an uncached extensionless item stays non-blocking while pending:
    uncached_bad = str(tmp_path / "dropped-blob")
    drop_list = Gdk.FileList.new_from_array([Gio.File.new_for_path(uncached_bad)])
    assert window._drop_files(None, drop_list, 20, 20)
    assert len(pending_probes) == 1
    heartbeat.clear()
    GLib.idle_add(lambda: (heartbeat.append("still-responsive"), GLib.SOURCE_REMOVE)[1])
    while ctx.pending():
        ctx.iteration(False)
    assert heartbeat == ["still-responsive"]
    _path3, _cancel3, cb3 = pending_probes.pop()
    cb3(False)
    assert states[-1] == ("error", "dropped-blob", True)
    assert opened_batches == []

    # And an uncached extensionless directory opens once resolved as is_dir=True:
    uncached_dir = str(tmp_path / "external-meeting-folder")
    dir_list = Gdk.FileList.new_from_array([Gio.File.new_for_path(uncached_dir)])
    assert window._drop_files(None, dir_list, 20, 20)
    assert len(pending_probes) == 1
    _path4, _cancel4, cb4 = pending_probes.pop()
    cb4(True)
    assert opened_batches == [(uncached_dir,)]


@pytest.fixture
def playback(tmp_path):
    """The window's real playback code and Player, with a saved meeting whose preroll has not run yet.

    *rename* gives the published file its title's name, as a draft title does; *release* lets the
    player's worker go on to the preroll. The page only records whether its controls work.
    """
    import threading
    import wave

    gi.require_version("Gst", "1.0")
    from gi.repository import Gst

    Gst.init(None)
    if Gst.ElementFactory.find("playbin") is None:
        pytest.skip("GStreamer playbin unavailable")
    from zirmeto.listen import ListenController
    from zirmeto.player import Player

    path = tmp_path / "Untitled.wav"
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", None))
        out.writeframes(bytes(2 * 16000 * 60))
    untitled = replace(
        meeting(tmp_path / "Recording-a", "Untitled", 1000), duration_ms=60_000, has_audio=True, audio_file=path
    )
    player = Player()
    player._pipeline.set_property("audio-sink", Gst.ElementFactory.make("fakesink", None))
    player._pipeline.get_property("audio-sink").set_property("sync", True)
    errors = []
    window = SimpleNamespace(
        player=player,
        meeting_page=None,
        _external_meeting=False,
        _playback_failed=False,
        _loaded_key=None,
        _loaded_directory=None,
        _loaded_audio=None,
        _attempted_audio=None,
        _rate=1.0,
        get_application=lambda: SimpleNamespace(watch_player=lambda _player: None),
    )
    window.listen = ListenController(lambda: window.player)
    for name in ("_audio_current", "_ensure_player", "_connect_player", "_playback_error"):
        setattr(window, name, getattr(LibraryWindow, name).__get__(window))
    window.meeting_page = SimpleNamespace(
        speakers_dialog=None, rebind_player=lambda _player: None, _error=lambda: errors.append(True)
    )
    window._connect_player()
    gate = threading.Event()
    player._queue(gate.wait, 30)
    assert window._ensure_player(untitled, preroll=False)

    def rename(name="Solar panel.wav"):
        titled = path.rename(tmp_path / name)
        return replace(untitled, title=titled.stem, audio_file=titled)

    def scanned(current):
        LibraryWindow._follow_audio(window, LibrarySnapshot(meetings=(current,)))

    yield SimpleNamespace(
        window=window, player=player, errors=errors, untitled=untitled, rename=rename, scanned=scanned, release=gate.set
    )
    gate.set()
    player.shutdown()
    assert player.settle(5)


def test_rename_before_a_deferred_preroll_loads_the_new_file(playback):
    """D-1532: the scan sees the new name before the preroll opens the old one."""
    from playback_events import wait_for_playback

    player, window = playback.player, playback.window
    assert player.prepare() is not None  # Queued on the worker, which is held.
    player.seek(20_000)
    titled = playback.rename()
    playback.scanned(titled)
    assert window._loaded_audio == titled.audio_file and player.position == 20_000
    playback.release()
    wait_for_playback(lambda: player._prerolled, "the renamed file's preroll")
    assert player.settle(5)
    assert player._pipeline.get_property("current-uri") == titled.audio_file.as_uri()
    assert playback.errors == [] and not window._playback_failed
    assert player.position == 20_000 and not player.playing


def test_rename_recovers_a_deferred_preroll_that_failed_on_the_old_file(playback):
    """D-1532: the preroll opens the old name before the scan sees the new one."""
    from playback_events import wait_for_playback

    player, window = playback.player, playback.window
    player.seek(20_000)
    titled = playback.rename()
    assert player.prepare() is not None
    playback.release()
    wait_for_playback(lambda: playback.errors, "the old file's error")
    assert window._playback_failed and window._loaded_key is None
    playback.scanned(playback.untitled)  # A scan from before the rename retries nothing.
    assert window._playback_failed
    playback.scanned(titled)
    assert not window._playback_failed and window._loaded_key == titled.key
    wait_for_playback(lambda: player._prerolled, "the renamed file's preroll")
    assert player.settle(5)
    assert len(playback.errors) == 1 and player.position == 20_000
    player.play()
    wait_for_playback(lambda: player.position > 20_000, "playback of the renamed file")
    assert len(playback.errors) == 1


@pytest.mark.parametrize("listening", [False, True])
def test_rename_during_playback_keeps_playing_and_listening(playback, listening):
    from playback_events import wait_for_playback

    player, window = playback.player, playback.window
    playback.release()
    if listening:
        turns = [SimpleNamespace(speaker="a", start_ms=start, end_ms=start + 20_000) for start in (10_000, 35_000)]
        window.listen.set_turns(turns)
        assert window.listen.start("a", 1)
    else:
        player.seek(35_000)
        player.play()
    wait_for_playback(lambda: player._prerolled and player.position > 35_000, "playback")
    before = player.position
    playback.scanned(playback.rename())
    assert player.playing and player.position == before
    assert window.listen.active == listening
    if listening:
        assert window.listen.index == 1 and player._span[0] == 55_500
    wait_for_playback(lambda: player._prerolled and player.position > before, "playback of the renamed file")
    assert playback.errors == []


def test_rename_at_the_end_still_plays_again_from_the_start(playback):
    from playback_events import wait_for_playback

    player = playback.player
    playback.release()
    player.seek(59_900)
    player.play()
    wait_for_playback(lambda: player._at_end, "the end")
    playback.scanned(playback.rename())
    assert player.position == 60_000 and not player.playing
    player.play()
    assert player.position == 0
    wait_for_playback(lambda: player._prerolled and 0 < player.position < 59_000, "playback from the start")
    assert playback.errors == []
