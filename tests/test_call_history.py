# SPDX-License-Identifier: GPL-3.0-or-later
"""The content-free call history: what it keeps, for how long, and what forgets it."""

import json

from cassini_talk import call_history
from cassini_talk.call_history import RETENTION_MS, CallHistory


class Wall:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


def test_entries_are_content_free_and_tabs_are_aliases(tmp_path):
    path = tmp_path / "history.jsonl"
    history = CallHistory(path, wall=Wall())
    history.record("callStarted", tab=("browser-instance", 812345))
    history.record(
        "recordingStarted", tab=("browser-instance", 812345), route="browser", automatic=True, recording="u1"
    )
    history.record("callStarted", tab=("browser-instance", 99))
    history.record("callEnded", tab=("browser-instance", 812345), reason="peersClosed")
    entries = call_history.read(path, now_ms=int(Wall()() * 1000))
    assert [(e["event"], e.get("tab")) for e in entries] == [
        ("callStarted", 1),
        ("recordingStarted", 1),
        ("callStarted", 2),
        ("callEnded", 1),
    ]
    assert set().union(*entries) <= {"at", "event", "reason", "route", "tab", "recording", "automatic"}
    assert "812345" not in path.read_text() and "browser-instance" not in path.read_text()
    assert path.stat().st_mode & 0o077 == 0


def test_a_week_is_kept_and_older_entries_go(tmp_path):
    path = tmp_path / "history.jsonl"
    wall = Wall()
    history = CallHistory(path, wall=wall)
    history.record("callStarted")
    wall.now += RETENTION_MS / 1000 + 1
    history.record("callEnded", reason="tabClosed")
    assert [e["event"] for e in call_history.read(path, now_ms=int(wall.now * 1000))] == ["callEnded"]


def test_the_file_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(call_history, "CAP", 5)
    path = tmp_path / "history.jsonl"
    history = CallHistory(path, wall=Wall())
    for _ in range(8):
        history.record("callStarted")
    assert len(call_history.read(path, now_ms=int(Wall()() * 1000))) == 5
    history.appended = 500  # The next append compacts the file itself.
    history.record("callEnded")
    assert len(path.read_text().splitlines()) == 5


def test_deleting_or_discarding_a_recording_forgets_its_entries(tmp_path):
    path = tmp_path / "history.jsonl"
    history = CallHistory(path, wall=Wall())
    history.record("recordingStarted", recording="gone")
    history.record("recordingStarted", recording="kept")
    history.record("discarded", recording="gone")
    call_history.forget("gone", path)
    entries = [json.loads(line) for line in path.read_text().splitlines()]
    assert [e["recording"] for e in entries] == ["kept"]
    assert call_history.read(path, recording="kept", now_ms=int(Wall()() * 1000))[0]["recording"] == "kept"


def test_an_unknown_event_is_refused_and_a_broken_line_is_skipped(tmp_path):
    import pytest

    path = tmp_path / "history.jsonl"
    history = CallHistory(path, wall=Wall())
    with pytest.raises(ValueError):
        history.record("title: Weekly sync")
    history.record("suppressed")
    with path.open("a") as stream:
        stream.write("not json\n")
    assert [e["event"] for e in call_history.read(path, now_ms=int(Wall()() * 1000))] == ["suppressed"]
