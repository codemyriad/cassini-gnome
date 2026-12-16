# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1274: a reopened Library window draws from a warm scanner and the last snapshot."""

import threading
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace

import pytest

from cassini_talk.library import LibraryCollectionScanner, LibrarySnapshot, Meeting
from cassini_talk.library_warm import WarmLibrary


def test_one_scanner_serves_every_window_of_the_process():
    made = []
    warm = WarmLibrary(lambda: made.append(object()) or made[-1])
    assert warm.scanner is warm.scanner
    assert len(made) == 1


def test_default_scanner_is_the_collection_scanner():
    assert isinstance(WarmLibrary().scanner, LibraryCollectionScanner)


def test_kept_library_is_handed_once_to_the_next_window_on_the_same_root(tmp_path):
    warm = WarmLibrary(object)
    snapshot = SimpleNamespace(unavailable=False, meetings=("a",))
    warm.keep(tmp_path, snapshot, "Meeting-a")
    kept = warm.take(Path(str(tmp_path)))
    assert kept.snapshot is snapshot and kept.selected_key == "Meeting-a"
    assert warm.take(tmp_path) is None, "A second window scans for itself"


def test_moved_library_is_not_drawn_from_the_old_root(tmp_path):
    warm = WarmLibrary(object)
    warm.keep(tmp_path / "old", SimpleNamespace(unavailable=False), None)
    assert warm.take(tmp_path / "new") is None
    assert warm.take(tmp_path / "old") is None, "Taking drops it either way"


def test_unread_or_unavailable_library_is_never_kept(tmp_path):
    warm = WarmLibrary(object)
    warm.keep(tmp_path, SimpleNamespace(unavailable=False), None)
    warm.keep(tmp_path, None, None)
    assert warm.take(tmp_path) is None
    warm.keep(tmp_path, SimpleNamespace(unavailable=True), None)
    assert warm.take(tmp_path) is None
    warm.keep(tmp_path, SimpleNamespace(unavailable=False), None)
    warm.forget()
    assert warm.take(tmp_path) is None


def test_capture_activity_before_first_scan_does_not_trigger_observers_or_clear_pending(tmp_path):
    """D-1274: reprojecting a warm snapshot on capture_changed() or _activity_tick()
    while the first real scan is still in flight must leave observers untouched,
    _observed_phases unset, and _pending True until _library_scanned() delivers."""
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
    except ValueError:
        pytest.skip("GTK/Adwaita window integration runs in distro jobs")
    from gi.repository import GLib

    from cassini_talk.library_monitor import LibraryMonitor
    from cassini_talk.library_window import LibraryWindow

    class FakeWidget:
        def __init__(self, visible=True):
            self.visible = visible
            self.child = None
            self.children = []
            self.selected_row = None

        def set_visible(self, value):
            self.visible = value

        def get_label(self):
            return getattr(self, "label", "")

        def set_label(self, value):
            self.label = value

        def set_visible_child_name(self, name):
            self.visible_name = name

        def get_visible_child_name(self):
            return getattr(self, "visible_name", "library")

        def set_spinning(self, value):
            self.spinning = value

        def handler_block(self, _handler):
            pass

        def handler_unblock(self, _handler):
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

        def get_selected_row(self):
            return self.selected_row

        def set_child(self, child):
            self.child = child

        def get_child(self):
            return self.child

    root = tmp_path / "Library"
    root.mkdir()
    meeting_id = "00000000-0000-4000-8000-000000005002"
    meeting_dir = root / f"Recording-{meeting_id}"
    stale_meeting = Meeting(
        id=meeting_id,
        directory=meeting_dir,
        title="Stale kept meeting",
        started_at_ms=1_793_107_000_000,
        duration_ms=60_000,
        lifecycle="recording",
        has_audio=True,
    )
    real_meeting = Meeting(
        id=meeting_id,
        directory=meeting_dir,
        title="Fresh scanned meeting",
        started_at_ms=1_793_107_000_000,
        duration_ms=65_000,
        lifecycle="saved",
        has_audio=True,
    )
    warm_snapshot = LibrarySnapshot(meetings=(stale_meeting,), directories=(meeting_dir,))
    real_snapshot = LibrarySnapshot(meetings=(real_meeting,), directories=(meeting_dir,))

    scan_started = threading.Event()
    allow_scan = threading.Event()

    class GatedScanner:
        def __init__(self, scan_root):
            self.root = scan_root

        def scan(self, *, capture_activity=None, changed_directories=None):
            scan_started.set()
            GLib.MainContext.default().wakeup()
            assert allow_scan.wait(timeout=5), "first scan gate was not released"
            return real_snapshot

    scanner = GatedScanner(root)
    warm = WarmLibrary(lambda: scanner)
    warm.keep(root, warm_snapshot, stale_meeting.key)

    recovery_observations = []
    library_observations = []
    trash_scans = []
    app = SimpleNamespace(
        library_recovery=SimpleNamespace(
            observe=recovery_observations.append,
            project=lambda snap: snap,
            activity={},
        ),
        meeting_trash=SimpleNamespace(
            scanned=lambda snap, _started: trash_scans.append(snap),
            project=lambda snap: snap,
            hides=lambda _d: False,
            allowed=lambda *_: False,
        ),
        observe_library=lambda snap, prev: library_observations.append((snap, prev)),
        comfort=SimpleNamespace(elapsed=lambda _m: 0),
        build_refresh=None,
        get_windows=lambda: [],
        recorder=None,
        _browser_stops=(),
        _pending_recording=None,
        _quitting=False,
        library_relocator=None,
    )

    activity_source = SimpleNamespace(snapshot={}, connected=True)
    window = SimpleNamespace(
        get_application=lambda: app,
        now_ms=1_793_107_080_000,
        tz=UTC,
        _fixed_now=None,
        _activity={},
        _activity_source=activity_source,
        _fixture_activity={},
        _source_snapshot=None,
        snapshot=None,
        _observed_phases=None,
        _pending=True,
        _awaiting_first_scan=True,
        drawn_from_warm=False,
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

    def fake_fill(row, meeting, sig=None):
        row.meeting = meeting
        row._row_signature = window._row_signature(meeting) if sig is None else sig
        row.set_child((meeting.key, meeting.lifecycle))

    def fake_row(meeting):
        row = FakeWidget()
        fake_fill(row, meeting)
        return row

    window._fill_row = fake_fill
    window._row = fake_row
    window._day_heading = lambda title: FakeWidget()
    for name in (
        "_library_scanned",
        "_draw_warm",
        "_project_activity",
        "_refresh_export",
        "_row_signature",
        "_updated",
        "_privacy_markup",
        "capture_changed",
        "_activity_tick",
    ):
        setattr(window, name, getattr(LibraryWindow, name).__get__(window))

    updated_calls = []
    real_updated = window._updated

    def counted_updated(snap):
        updated_calls.append(snap)
        return real_updated(snap)

    window._updated = counted_updated

    monitor = LibraryMonitor(
        window._library_scanned,
        root=root,
        capture_activity=lambda: window._activity,
        debounce_ms=0,
        scanner=scanner,
    )
    window.monitor = monitor

    def dispatch_until(predicate):
        expired = []
        timer = GLib.timeout_add_seconds(5, lambda: expired.append(True) or False)
        try:
            while not predicate():
                assert not expired, "first scan delivery did not arrive"
                GLib.MainContext.default().iteration(True)
        finally:
            if not expired:
                GLib.source_remove(timer)

    try:
        monitor.refresh()
        dispatch_until(scan_started.is_set)

        window._draw_warm(warm)
        assert len(updated_calls) == 1
        assert window.drawn_from_warm is True
        assert window._pending is True
        assert window._awaiting_first_scan is True
        assert window._observed_phases is None
        assert recovery_observations == []
        assert library_observations == []
        assert trash_scans == []

        # Capture activity reprojects the warm snapshot via capture_changed() while
        # the first real scan is still blocked; observers and _pending must hold.
        activity_source.snapshot = {meeting_id: "saving"}
        window.capture_changed()
        assert len(updated_calls) == 2
        assert window.snapshot.meetings[0].lifecycle == "saving"
        assert window._pending is True
        assert window._awaiting_first_scan is True
        assert window._observed_phases is None
        assert recovery_observations == []
        assert library_observations == []
        assert trash_scans == []

        # _activity_tick() reprojecting the warm snapshot must likewise hold.
        activity_source.snapshot = {meeting_id: "recording"}
        window._activity_tick()
        assert len(updated_calls) == 3
        assert window.snapshot.meetings[0].lifecycle == "recording"
        assert window._pending is True
        assert window._awaiting_first_scan is True
        assert window._observed_phases is None
        assert recovery_observations == []
        assert library_observations == []
        assert trash_scans == []

        # Only _library_scanned() ends the guard and runs observers from a clean baseline.
        activity_source.snapshot = {}
        allow_scan.set()
        dispatch_until(lambda: not window._pending)

        assert window._pending is False
        assert window._awaiting_first_scan is False
        assert trash_scans and trash_scans[0] is real_snapshot
        assert len(recovery_observations) >= 1
        assert len(library_observations) >= 1
        assert library_observations[0][1] is None
        assert window._observed_phases == {
            real_meeting.key: (
                real_meeting.lifecycle,
                real_meeting.capture_state,
                real_meeting.published_file is not None,
            )
        }
    finally:
        allow_scan.set()
        monitor.close()
