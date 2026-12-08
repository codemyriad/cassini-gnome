# SPDX-License-Identifier: GPL-3.0-or-later
"""D116 (D-1289, D-1292) marked moments: the shared vectors, meeting.json edits and text exports.

No gi at module level: the minimal-env Meson job runs this file.
"""

import json
from pathlib import Path

import pytest

from cassini_talk import moments, portable
from cassini_talk.library_v2 import xschema

ROOT = Path(__file__).resolve().parents[1]
VECTORS = ROOT / "ux/library-vectors/round-trip"
MARK = json.loads((VECTORS / "mark-moment.json").read_text())


def factory(*ids):
    return iter(ids).__next__


def forbid():
    raise AssertionError("an id was minted where every moment already had one")


@pytest.mark.parametrize("case", MARK["markCases"], ids=lambda case: case["name"])
def test_mark_cases(case):
    assert MARK["dedupeWindowMs"] == moments.DEDUPE_MS
    added, result = moments.mark(case["existing"], case["insert"]["atMs"], uuid_factory=factory(case["insert"]["id"]))
    assert added is case["expectedAdded"]
    assert result == case["expectedMoments"]


@pytest.mark.parametrize("case", MARK["entryPointCases"], ids=lambda case: case["name"])
def test_entry_points(case):
    at = moments.position_for(
        case["source"],
        playhead_ms=case.get("playheadMs"),
        turn_start_ms=case.get("turnFirstWordStartMs"),
        recording_ms=case.get("recordingMs"),
    )
    assert at == case["expectedAtMs"]


@pytest.mark.parametrize("case", MARK["readerNormalizationCases"], ids=lambda case: case["name"])
def test_reader_normalization(case):
    assert moments.label_of(case["input"]) == case["expectedLabel"]
    (written,) = moments.normalize([case["input"]], uuid_factory=factory("40000000-0000-4000-8000-000000000001"))
    assert ("id" not in case["input"]) is case["requiresIdAssignmentOnWrite"]
    assert written["id"] == case["input"].get("id", "40000000-0000-4000-8000-000000000001")
    assert written.get("label") == case["expectedLabel"]
    assert ("label" in written) is (case["expectedLabel"] is not None)


@pytest.mark.parametrize("case", MARK["removeCases"], ids=lambda case: case["name"])
def test_remove_cases(case):
    assert moments.remove(case["existing"], case["removeId"]) == case["expectedMoments"]


def test_marked_moments_vector_round_trips_through_the_library_file():
    """meeting.json -> .opus -> meeting.json, and GNOME's writer split puts moments in x.meeting."""
    meeting = json.loads((VECTORS / "marked-moments.meeting.json").read_text())
    expected = json.loads((VECTORS / "marked-moments.expected.json").read_text())
    embedded = portable.read_meeting(str(VECTORS / "marked-moments.opus"))
    ours = embedded.manifest["x"][xschema.DOMAIN]
    assert xschema.valid(ours)
    rebuilt = xschema.rebuild(ours, embedded.manifest["x"].get(xschema.NOTES_DOMAIN), session_exists=False)
    assert rebuilt == meeting == expected["rebuiltMeetingJson"]
    assert [m["atMs"] for m in moments.items(rebuilt)] == expected["momentsAtMsSorted"]
    # Already in writer form: a GNOME write changes nothing and mints no id.
    assert moments.normalized_changes(rebuilt, uuid_factory=forbid) == {}
    written = xschema.private_data(
        rebuilt, origin=ours["origin"], automatic_title=ours.get("automaticTitle"), base=ours
    )
    assert written["meeting"]["moments"] == ours["meeting"]["moments"]
    assert "moments" not in written.get("passthrough", {})
    assert xschema.notes_domain(None, rebuilt["notes"])["notes"] == expected["legacyNotesUntouched"]


def test_pre_d116_passthrough_moments_migrate_on_the_next_write():
    expected = json.loads((VECTORS / "marked-moments-passthrough.expected.json").read_text())
    embedded = portable.read_meeting(str(VECTORS / "marked-moments-passthrough.opus"))
    ours = embedded.manifest["x"][xschema.DOMAIN]
    assert "moments" in ours["passthrough"] and xschema.valid(ours)
    rebuilt = xschema.rebuild(ours, embedded.manifest["x"].get(xschema.NOTES_DOMAIN), session_exists=False)
    assert rebuilt == expected["rebuiltMeetingJson"]
    assert moments.count(rebuilt) == 3
    fix = moments.normalized_changes(rebuilt, uuid_factory=factory(*expected["injectedMomentIds"]))
    migrated = xschema.private_data(dict(rebuilt, **fix), origin="Recording", automatic_title="Mixed-version edit")
    assert migrated == expected["migratedX"]
    assert xschema.valid(migrated)
    # A second write keeps the assigned id.
    again = xschema.rebuild(migrated, None, session_exists=False)
    assert moments.normalized_changes(again, uuid_factory=forbid) == {}


def test_absent_moments_stay_absent():
    assert moments.normalized_changes({"id": "x"}) == {}
    assert moments.count({}) == 0 and moments.items(None) == []
    meeting = json.loads((VECTORS / "user-started-at.meeting.json").read_text())
    ours = xschema.private_data(meeting, origin="Received", automatic_title=None)
    assert "moments" not in ours["meeting"] and "moments" not in ours.get("passthrough", {})


def test_items_skip_malformed_entries_and_sort():
    value = [{"atMs": 5000}, {"atMs": -1}, "x", {"atMs": True}, {"atMs": 10}, {"atMs": 1.5}]
    assert [m["atMs"] for m in moments.items({"moments": value})] == [10, 5000]
    assert moments.count({"moments": "nope"}) == 0


def test_mark_never_writes_a_placeholder_label_and_clamps_negative_positions():
    added, value = moments.mark([], -20, uuid_factory=factory("a"))
    assert added and value == [{"id": "a", "atMs": 0}]


# meeting.json edits (unpublished working copy) ------------------------------------------------


@pytest.fixture
def directory(tmp_path, monkeypatch):
    from cassini_talk.recording_session import RecordingSession

    root = tmp_path / "Library"
    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    session = RecordingSession(root, source="gnome")
    session.add_track("system", None, "system", 16000, 1)
    session.append("system", b"\x01\x00" * 16000 * 6, 0)
    session.finish()
    return session.directory


def test_mark_and_remove_edit_meeting_json(directory):
    from cassini_talk.meeting_store import read_metadata

    assert "moments" not in read_metadata(directory)
    added, value = moments.mark_meeting(directory, 4500)
    assert added and [m["atMs"] for m in value] == [4500]
    revision = read_metadata(directory)["revision"]
    # Within 1 s: nothing written, not even a revision.
    added, _ = moments.mark_meeting(directory, 5499)
    assert not added and read_metadata(directory)["revision"] == revision
    moments.mark_meeting(directory, 1000)
    stored = read_metadata(directory)["moments"]
    assert [m["atMs"] for m in stored] == [1000, 4500]
    assert all(set(m) == {"id", "atMs"} for m in stored)
    remaining = moments.remove_from_meeting(directory, stored[1]["id"])
    assert read_metadata(directory)["moments"] == remaining == [stored[0]]
    revision = read_metadata(directory)["revision"]
    moments.remove_from_meeting(directory, "unknown")
    assert read_metadata(directory)["revision"] == revision


def test_library_meeting_reads_the_count(directory):
    from cassini_talk.library import LibraryScanner

    moments.mark_meeting(directory, 0)
    moments.mark_meeting(directory, 3000)
    (meeting,) = LibraryScanner(directory.parent).scan().meetings
    assert moments.count(meeting.metadata) == 2


def test_text_exports_leave_marked_moments_out(directory):
    """D116 / HARMONY §9: Markdown and the other text formats never carry marked moments."""
    from cassini_talk.export_model import model_projection
    from cassini_talk.exporting import TEXT_FORMATS
    from cassini_talk.meeting_store import atomic_json, update_metadata
    from cassini_talk.speaker_edits import current_meeting

    words = [dict(speaker="a", startMs=i * 1000, endMs=i * 1000 + 800, text=f"w{i}") for i in range(5)]
    atomic_json(directory / "transcript.json", dict(format="cassini.words.v1", language="en", items=words))
    update_metadata(
        directory,
        speakers=[dict(id="a", name="Ana", provenance="user", colourIndex=0)],
        transcript=dict(
            status="done", reference=dict(kind="sidecar", file="transcript.json", format="cassini.words.v1")
        ),
    )
    before = {
        kind: render(model_projection(current_meeting(directory))) for kind, (render, *_r) in TEXT_FORMATS.items()
    }
    update_metadata(directory, moments=[{"id": "m1", "atMs": 2000, "label": "Kickoff"}])
    after = {kind: render(model_projection(current_meeting(directory))) for kind, (render, *_r) in TEXT_FORMATS.items()}
    assert after == before
    assert not any("Kickoff" in body for body in after.values())


@pytest.mark.parametrize("identifier", ["moments.card.heading", "moments.rowCount.a11y"])
def test_count_strings_format_with_their_count_placeholder(identifier):
    from cassini_talk.strings import plural

    assert plural(identifier, 1, count=1) == "1 marked moment"
    assert plural(identifier, 3, count=3) == "3 marked moments"


def test_previews_on_an_eleven_hour_transcript_stay_cheap():
    """BUG-CLASSES #1/#4: one sort per transcript, then a bisect per moment; words need not be start-sorted."""
    import time
    from types import SimpleNamespace

    count = 100_000
    words = [SimpleNamespace(speaker=f"s{(i // 7) % 3}", start_ms=i * 400, text=f"w{i}") for i in range(count)]
    words[10], words[11] = words[11], words[10]  # canonical order is not start order
    started = time.thread_time()
    index = moments.WordIndex(words)
    previews = [index.preview(at, str) for at in range(0, count * 400, count * 400 // 2000)]
    assert time.thread_time() - started < 2.0, "previews are not near-linear"
    assert len(previews) == 2000
    assert index.preview(0, str) == ("s0", "w0 w1 w2 w3 w4 w5 w6")
    assert index.preview(4 * 400 + 10, str) == ("s0", "w4 w5 w6")
    assert index.preview(-5, str)[1].startswith("w0")
    assert moments.WordIndex([]).preview(1000, str) == (None, "")
