# SPDX-License-Identifier: GPL-3.0-or-later
# ruff: noqa: E402 - runtime-dependent fixtures follow explicit dependency checks.
"""D116 (D-1292): marked moments ride in the Library file's x….meeting.moments, never passthrough."""

import pytest

pytest.importorskip("numpy")
gi = pytest.importorskip("gi")
try:
    gi.require_version("Gst", "1.0")
except ValueError:
    pytest.skip("Real publication tests require GStreamer", allow_module_level=True)

from library_v2_support import simple_session

from cassini_talk import meeting_store, moments, portable
from cassini_talk.library import LibraryScanner
from cassini_talk.library_edits import commit_metadata, transaction
from cassini_talk.library_v2 import finalize, xschema


def file_x(root):
    (meeting,) = LibraryScanner(root).scan().meetings
    embedded = portable.read_meeting(str(meeting.audio_file))
    return meeting, embedded.manifest["x"][xschema.DOMAIN]


def audio_digest(path):
    with path.open("rb") as stream:
        return portable.compute_audio_digest(stream)["sha256"]


def test_moments_marked_while_recording_are_published_with_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    sid, directory = simple_session(tmp_path, 0.1)
    moments.mark_meeting(directory, 50)
    moments.mark_meeting(directory, 1500)
    stored = meeting_store.read_metadata(directory)["moments"]
    finalize.finalize(tmp_path, sid, zone="Europe/Rome")
    meeting, ours = file_x(tmp_path)
    assert ours["meeting"]["moments"] == stored
    assert "moments" not in ours.get("passthrough", {})
    assert moments.count(meeting.metadata) == 2


def test_marking_and_removing_on_a_published_meeting_rewrites_only_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    sid, directory = simple_session(tmp_path, 0.1)
    result = finalize.finalize(tmp_path, sid, zone="Europe/Rome")
    digest = audio_digest(tmp_path / result.name)
    _meeting, ours = file_x(tmp_path)
    assert "moments" not in ours["meeting"]
    added, value = moments.mark_meeting(directory, 2000)
    assert added
    meeting, ours = file_x(tmp_path)
    assert ours["meeting"]["moments"] == value == meeting_store.read_metadata(directory)["moments"]
    assert audio_digest(meeting.audio_file) == digest
    remaining = moments.remove_from_meeting(directory, value[0]["id"])
    _meeting, ours = file_x(tmp_path)
    assert remaining == [] and ours["meeting"]["moments"] == []


def test_a_pre_d116_passthrough_copy_moves_into_meeting_with_ids_on_the_next_edit(tmp_path, monkeypatch):
    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    sid, directory = simple_session(tmp_path, 0.1)
    finalize.finalize(tmp_path, sid, zone="Europe/Rome")
    legacy = [{"atMs": 1200, "futureMeta": 1}, {"id": "keep", "atMs": 6000, "label": "Marked moment"}]
    # What a pre-D116 build writes: moments is not one of its x.meeting keys.
    keys = tuple(key for key in xschema.MEETING_KEYS if key != "moments")
    with monkeypatch.context() as patch:
        patch.setattr(xschema, "MEETING_KEYS", keys)
        patch.setattr(moments, "normalized_changes", lambda meeting, **_: {})
        with transaction(directory):
            commit_metadata(directory, meeting_store.read_metadata(directory), dict(moments=legacy))
    _meeting, ours = file_x(tmp_path)
    assert ours["passthrough"]["moments"] == legacy and "moments" not in ours["meeting"]
    (directory / "meeting.json").unlink()  # read back from the file alone
    added, _value = moments.mark_meeting(directory, 9000)
    assert added
    meeting, ours = file_x(tmp_path)
    written = ours["meeting"]["moments"]
    assert "moments" not in ours.get("passthrough", {})
    assert [m["atMs"] for m in written] == [1200, 6000, 9000]
    assert written[0]["futureMeta"] == 1 and written[0]["id"]
    assert written[1] == {"id": "keep", "atMs": 6000}
    assert meeting_store.read_metadata(directory)["moments"] == written
