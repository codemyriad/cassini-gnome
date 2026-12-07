# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1274: a reopened Library window draws from a warm scanner and the last snapshot (no gi)."""

from pathlib import Path
from types import SimpleNamespace

from cassini_talk.library import LibraryCollectionScanner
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
