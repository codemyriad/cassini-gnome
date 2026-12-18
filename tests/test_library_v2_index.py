# SPDX-License-Identifier: GPL-3.0-or-later
# ruff: noqa: E402 - runtime-dependent fixtures follow explicit dependency checks.
"""S-12 app scanner: one row across capture/publish/recovery, without writes."""

import hashlib
import json
import shutil
from contextlib import closing
from pathlib import Path

import pytest

pytest.importorskip("numpy")
gi = pytest.importorskip("gi")
try:
    gi.require_version("Gst", "1.0")
except ValueError:
    pytest.skip("Real publication tests require GStreamer", allow_module_level=True)

from library_v2_support import simple_session
from test_library import capture

from zirmeto.library import LibraryScanner
from zirmeto.library_v2 import finalize, journal


def fingerprints(root):
    return {
        str(path.relative_to(root)): (
            path.stat().st_ino,
            path.stat().st_mtime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink()
    }


def test_hidden_capture_becomes_one_published_row_and_scan_never_repairs(tmp_path):
    sid, directory = simple_session(tmp_path, 0.1)
    scanner = LibraryScanner(tmp_path)
    active = scanner.scan(capture_activity={sid: "recording"})
    assert len(active.meetings) == 1 and active.meetings[0].lifecycle == "recording"
    assert active.meetings[0].directory == directory
    assert active.meetings[0].published_file is None
    result = finalize.finalize(tmp_path, sid, zone="Europe/Rome")
    before = fingerprints(tmp_path)
    saving = scanner.scan(capture_activity={sid: "saving"})
    assert len(saving.meetings) == 1
    meeting = saving.meetings[0]
    assert meeting.id == sid and meeting.directory == directory
    assert meeting.lifecycle == "saving"
    assert meeting.published_file == tmp_path / result.name
    assert meeting.audio_file == meeting.published_file
    assert meeting.has_audio and meeting.metadata["published"] is True
    assert scanner.scan().meetings[0].lifecycle == "saved"
    assert fingerprints(tmp_path) == before


def test_root_file_is_complete_without_the_hidden_session(tmp_path):
    sid, directory = simple_session(tmp_path, 0.1)
    result = finalize.finalize(tmp_path, sid, zone="Europe/Rome")
    shutil.rmtree(directory)
    (meeting,) = LibraryScanner(tmp_path).scan().meetings
    assert meeting.id == sid and meeting.origin == "own"
    assert meeting.audio_file == tmp_path / result.name
    assert meeting.has_audio and not meeting.tracks and meeting.metadata_editable
    assert meeting.transcript == "none"


def test_missing_published_file_is_not_an_interrupted_recording(tmp_path):
    from zirmeto import portable
    from zirmeto.meeting_store import update_metadata

    sid, _directory = simple_session(tmp_path, 0.1)
    result = finalize.finalize(tmp_path, sid, zone="Europe/Rome")
    update_metadata(
        _directory,
        speakers=[dict(id="a", name=None, provenance="unnamed", colourIndex=0)],
        transcript=dict(status="done", reference=None),
        transcript_body=dict(
            format=portable.WORDS_FORMAT, items=[dict(speaker="a", startMs=0, endMs=90, text="File words")]
        ),
    )
    update_metadata(_directory, transient=True, transcript=dict(status="queued", reference=None))
    (before,) = LibraryScanner(tmp_path).scan().meetings
    assert before.listening_turns
    (tmp_path / result.name).unlink()
    (meeting,) = LibraryScanner(tmp_path).scan().meetings
    assert not meeting.listening_turns
    assert meeting.id == sid and meeting.published_missing
    assert meeting.interrupted_at_ms is None and not meeting.can_write_down
    assert meeting.publication_notice == "library.publishedMissing" and not meeting.has_audio
    assert meeting.transcript == "none" and not meeting.words and not meeting.turns and not meeting.speakers
    assert meeting.badge() is None
    assert any(d.code == "published-file-missing" for d in meeting.diagnostics)


def test_pending_delete_suppresses_file_and_session_before_any_trash_step(tmp_path):
    sid, _directory = simple_session(tmp_path, 0.1)
    result = finalize.finalize(tmp_path, sid, zone="Europe/Rome")
    layout = journal.Layout(tmp_path)
    entry = journal.new_entry(
        "delete",
        origin="Recording",
        session_id=sid,
        phase="intent",
        session=layout.relative(layout.session("Recording", sid)),
        oldPath=result.name,
        newPath=None,
    )
    journal.write(layout, entry)
    before = fingerprints(tmp_path)
    assert not LibraryScanner(tmp_path).scan().meetings
    assert fingerprints(tmp_path) == before


def test_legacy_folder_and_new_published_file_both_remain_readable(tmp_path):
    old = capture(tmp_path)
    old.finish()
    sid, _directory = simple_session(tmp_path, 0.1)
    finalize.finalize(tmp_path, sid, zone="Europe/Rome")
    rows = LibraryScanner(tmp_path).scan().meetings
    assert {m.id for m in rows} == {old.manifest["id"], sid}


def test_stage_partial_dotfile_symlink_and_directory_are_not_meetings(tmp_path):
    for name in (".private.opus", "unfinished.opus.stage", "unfinished.partial"):
        (tmp_path / name).write_bytes(b"bad")
    (tmp_path / "directory.opus").mkdir()
    (tmp_path / "linked.opus").symlink_to(tmp_path / ".private.opus")
    assert not LibraryScanner(tmp_path).scan().meetings
    (tmp_path / "broken.opus").write_bytes(b"bad")
    (meeting,) = LibraryScanner(tmp_path).scan().meetings
    assert meeting.transcript == "damaged" and not meeting.has_audio


def test_published_projection_is_reused_when_another_session_changes(tmp_path):
    sid, _directory = simple_session(tmp_path, 0.1)
    finalize.finalize(tmp_path, sid, zone="Europe/Rome")
    scanner = LibraryScanner(tmp_path)
    (first,) = scanner.scan().meetings
    sid2, _ = simple_session(tmp_path, 0.1, title="Another")
    rows = scanner.scan().meetings
    assert next(m for m in rows if m.id == sid) is first
    assert {m.id for m in rows} == {sid, sid2}


def test_no_x_root_file_is_read_play_only_until_step_five(tmp_path):
    from zirmeto import portable
    from zirmeto.library_v2 import edit, xschema
    from zirmeto.portable_writer import MANIFEST_MIME, chunk_set

    sid, directory = simple_session(tmp_path, 0.1)
    result = finalize.finalize(tmp_path, sid)
    path = tmp_path / result.name
    manifest = portable.read_meeting(str(path)).manifest
    manifest["x"].pop(xschema.DOMAIN)
    tags, _ = chunk_set(edit.MANIFEST_PREFIX, manifest, MANIFEST_MIME)
    with path.open("rb") as stream:
        vendor, fields = edit.comment_fields(stream)
    fields = edit.edited_fields(fields, tags, chunk_prefixes=(edit.MANIFEST_PREFIX,))
    stage = path.with_suffix(".test-stage")
    edit.rewrite(path, stage, fields, vendor)
    edit.verify(stage)
    stage.replace(path)
    shutil.rmtree(directory)
    before = fingerprints(tmp_path)
    (meeting,) = LibraryScanner(tmp_path).scan().meetings
    assert meeting.has_audio and meeting.audio_file == path
    assert not meeting.metadata_editable and not meeting.can_write_down
    assert fingerprints(tmp_path) == before


def test_published_preview_uses_current_chip_speaker_names(tmp_path):
    from zirmeto import portable
    from zirmeto.meeting_store import update_metadata

    sid, directory = simple_session(tmp_path, 2.0)
    finalize.finalize(tmp_path, sid, zone="Europe/Rome")
    speakers = [
        dict(id=s, name=name, provenance="user", colourIndex=i)
        for i, (s, name) in enumerate((("a", "Ada"), ("b", "Ben")))
    ]
    update_metadata(
        directory,
        speakers=speakers,
        transcript=dict(status="done", reference=None),
        transcript_body=dict(
            format=portable.WORDS_FORMAT,
            items=[
                dict(speaker="a", startMs=0, endMs=1000, text="Before"),
                dict(speaker="b", startMs=900, endMs=1100, text="Reply"),
                dict(speaker="a", startMs=1000, endMs=2000, text="after"),
            ],
        ),
    )
    scanner = LibraryScanner(tmp_path)
    (meeting,) = scanner.scan().meetings
    assert meeting.preview_turns[0].text == "Before (Ben: Reply) after"
    speakers[1]["name"] = "Bea"
    update_metadata(directory, speakers=speakers)
    (meeting,) = scanner.scan().meetings
    assert meeting.preview_turns[0].text == "Before (Bea: Reply) after"
    assert "(Bea: Reply)" in meeting.quote_line


@pytest.mark.parametrize(
    "case",
    json.loads((Path(__file__).parent / "ux/transcription-parity/cohere-policy-vectors.json").read_bytes())[
        "retryCases"
    ],
    ids=lambda case: case["outcome"],
)
def test_style_replacement_is_atomic(tmp_path, case):
    from concurrent.futures import CancelledError

    from zirmeto import cohere_model, portable
    from zirmeto.meeting_store import read_metadata, update_metadata
    from zirmeto.transcription import REFERENCE, TranscriptionQueue

    sid, directory = simple_session(tmp_path, 0.1)
    result = finalize.finalize(tmp_path, sid, zone="Europe/Rome")

    def commit(word, style, check=None):
        update_metadata(
            directory,
            speakers=[dict(id="a", name=None, provenance="unnamed", colourIndex=0)],
            transcript=dict(status="done", reference=None, model=cohere_model.MODEL_TAG),
            transcript_body=dict(
                format=portable.WORDS_FORMAT, items=[dict(speaker="a", startMs=0, endMs=90, text=word)]
            ),
            recordingDetails=dict(
                writingDown=dict(
                    transcriptStyle=style,
                    recognitionProfile=cohere_model.FINAL_PROFILE,
                    wallDurationMs=200,
                    resumed=False,
                    speakerSeparation=dict(status="skipped", reason="modelsNotInstalled"),
                )
            ),
            before_commit=check,
        )

    commit("prior", case["prior"])
    update_metadata(
        directory,
        transient=True,
        transcript=dict(status="running", reference=REFERENCE, replacingDefault=True, jobStyle=case["requested"]),
    )
    if case["outcome"] == "success":
        commit("new", case["requested"])
    else:
        error = CancelledError if case["outcome"] == "cancel" else OSError

        def interrupt():
            raise error()

        with pytest.raises(error):
            commit("new", case["requested"], interrupt)
        queue = TranscriptionQueue(lambda _: None, lambda _: None, root=tmp_path)
        try:
            if case["outcome"] == "cancel":
                queue._finish_stop(directory, {directory}, lambda: None)
            else:
                queue._failed(directory, OSError())
        finally:
            queue.close()
    assert read_metadata(directory)["transcript"]["status"] == "done"
    sync = tmp_path / "sync"
    sync.mkdir()
    shutil.copy2(tmp_path / result.name, sync)
    for root in (tmp_path, sync):
        meeting = LibraryScanner(root).scan().meetings[0]
        assert [word.text for word in meeting.words] == [case["expectedWords"]]
        assert meeting.metadata["recordingDetails"]["writingDown"]["transcriptStyle"] == case["expectedStyle"]


@pytest.mark.parametrize(
    "case",
    json.loads((Path(__file__).parent / "ux/transcription-parity/cohere-policy-vectors.json").read_bytes())[
        "portableCases"
    ],
    ids=lambda c: c["id"],
)
def test_portable_styles(tmp_path, case):
    import subprocess
    import zipfile

    from gi.repository import Gio

    from zirmeto import cohere_model, portable
    from zirmeto.identity import settings
    from zirmeto.library_v2 import edit, xschema
    from zirmeto.meeting_store import update_metadata
    from zirmeto.received import import_received
    from zirmeto.zip_export import export_meetings_zip

    sid, directory = simple_session(tmp_path, 0.1)
    source = tmp_path / finalize.finalize(tmp_path, sid, zone="Europe/Rome").name
    shutil.copy(Path(__file__).parents[1] / "data/io.codemyriad.Zirmeto.gschema.xml", tmp_path)
    subprocess.run(["glib-compile-schemas", "--strict", str(tmp_path)], check=True)
    schemas = Gio.SettingsSchemaSource.new_from_directory(str(tmp_path), None, False)
    prefs = settings(source=schemas, backend=Gio.memory_settings_backend_new())
    engine = case.get("engine", cohere_model.MODEL_ID)
    if engine == "whistle":
        assert not cohere_model.offers_style(engine)
    update_metadata(
        directory,
        speakers=[dict(id="a", name=None, provenance="unnamed", colourIndex=0)],
        transcript=dict(
            status="done", reference=None, model="whistle" if engine == "whistle" else cohere_model.MODEL_TAG
        ),
        transcript_body=dict(format=portable.WORDS_FORMAT, items=[dict(speaker="a", startMs=0, endMs=90, text="word")]),
        recordingDetails=dict(
            writingDown=dict(
                wallDurationMs=200,
                resumed=False,
                speakerSeparation=dict(status="skipped", reason="modelsNotInstalled"),
                **case["writingDown"],
            )
        ),
    )
    live = portable.read_meeting(str(source))
    manifest = live.manifest
    x = manifest["x"][xschema.DOMAIN]
    if "transcriptStyles" in case:
        x["transcriptStyles"] = case["transcriptStyles"].copy()
    default = case["defaultId"]
    ids = list(case["expected"])
    expected = {key: style for key, style in case["expected"].items() if style}
    entry = manifest["transcripts"][0]
    # Overlay the pre-binding fragments on a real file and upgrade them on the first write.
    x.pop("transcriptStylePayloads", None)
    x["meeting"]["recordingDetails"]["writingDown"].pop("transcriptId", None)
    payloads = {key: entry["payloadRef"]["sha256"] for key in ids}
    with source.open("rb") as stream:
        vendor, fields = edit.comment_fields(stream)
    for i, selected in enumerate([default, *ids, default]):
        manifest["transcripts"] = [dict(entry, id=key, default=key == selected) for key in ids]
        styles = xschema.read_styles(manifest["x"], default, payloads)
        xschema.write_styles(manifest["x"], selected, payloads, styles)
        assert xschema.valid(x)
        default = selected
        root = tmp_path / f"sync-{i}"
        root.mkdir()
        target = root / source.name
        tags = dict(CASSINI_TRANSCRIPT_IDS=",".join(ids), CASSINI_TRANSCRIPT_DEFAULT=selected)
        edit.rewrite(source, target, edit.rewrite_fields(fields, live, tags, manifest=manifest), vendor)
        edit.verify(target)
        (meeting,) = LibraryScanner(root).scan().meetings
        _check_single_style(meeting, expected.get(default), tmp_path / f"resolved-{i}")
        with zipfile.ZipFile(export_meetings_zip([meeting], tmp_path / "exports")) as archive:
            exported = archive.extract(archive.namelist()[0], tmp_path / f"export-{i}")
        opposite = "verbatim" if expected.get(default) == "clean" else "clean"
        assert prefs.set_string("transcript-style", opposite)
        imported = import_received(exported, tmp_path / f"received-{i}")
        assert imported.embedded_style != prefs.get_string("transcript-style")
        assert imported.embedded_style == case["expected"][default]
        for path in (target, imported.audio_file):
            reopened = portable.read_meeting(str(path))
            assert reopened.default_transcript_id == default
            saved = reopened.manifest["x"][xschema.DOMAIN]
            assert xschema.valid(saved)
            assert {key: xschema.embedded_style(reopened, key) for key in ids} == case["expected"]
            assert saved.get("transcriptStyles") == (expected if len(ids) > 1 and expected else None)
            assert ("transcriptStyle" in saved["meeting"]["recordingDetails"]["writingDown"]) == (default in expected)
        if "transcriptStyles" in case:
            from copy import deepcopy

            missing = deepcopy(x)
            missing["meeting"].pop("recordingDetails")
            ext = {xschema.DOMAIN: missing}
            xschema.write_styles(ext, "t2", payloads, styles)
            assert xschema.valid(missing)
            assert "recordingDetails" not in missing["meeting"]
            assert xschema.read_styles(ext, "t2", payloads) == expected


@pytest.mark.parametrize("opaque", ["future", False, None, [1]])
def test_style_write_preserves_unknown_shared_namespace(opaque, tmp_path):
    from dataclasses import replace

    from zirmeto.library_v2 import xschema
    from zirmeto.portable_writer import descriptors

    extension = {xschema.NOTES_DOMAIN: opaque}
    xschema.write_styles(extension, "t1", {"t1": "a" * 64}, {"t1": "clean"})
    xschema.sync_notes(extension, [])
    with pytest.raises(ValueError, match="Invalid shared notes"):
        xschema.sync_notes(extension, [{"atMs": 1, "text": "Remember"}])
    assert extension == {xschema.NOTES_DOMAIN: opaque}
    assert xschema.read_styles(extension, "t1", {"t1": "a" * 64}) == {}
    extension[xschema.DOMAIN] = {"schema": 1, "meeting": {"recordingDetails": {"writingDown": {}}}}
    xschema.write_styles(extension, "t1", {"t1": "a" * 64}, {"t1": "clean"})
    assert extension[xschema.NOTES_DOMAIN] == opaque
    assert xschema.read_styles(extension, "t1", {"t1": "a" * 64}) == {"t1": "clean"}
    capture(tmp_path)
    (meeting,) = LibraryScanner(tmp_path).scan().meetings
    digest = dict(channels=1, sampleCount=16000, durationMs=1000, sha256="0" * 64)
    meeting = replace(meeting, extensions={xschema.NOTES_DOMAIN: opaque})
    _, manifest = descriptors(meeting, digest)
    assert manifest["x"][xschema.NOTES_DOMAIN] == opaque
    with pytest.raises(ValueError, match="Invalid shared notes"):
        descriptors(replace(meeting, notes=({"atMs": 1, "text": "Remember"},)), digest)
    unplaced = replace(meeting.tracks[0], start_offset_ms=None)
    with pytest.raises(ValueError, match="Invalid shared recovery metadata"):
        descriptors(replace(meeting, tracks=(unplaced,)), digest)
    nested = replace(meeting, extensions={xschema.NOTES_DOMAIN: {"recovery": opaque}}, tracks=(unplaced,))
    with pytest.raises(ValueError, match="Invalid shared recovery metadata"):
        descriptors(nested, digest)


@pytest.mark.parametrize("opaque", ["future", False, None, [1]])
@pytest.mark.parametrize("native_style", [False, True])
def test_unrelated_edits_keep_opaque_shared_data_and_reject_a_destructive_note(tmp_path, opaque, native_style):
    import zipfile

    from zirmeto import cohere_model, portable
    from zirmeto.exporting import export_meeting
    from zirmeto.library_v2 import edit, xschema
    from zirmeto.meeting_store import update_metadata
    from zirmeto.received import import_received
    from zirmeto.zip_export import export_meetings_zip

    sid, directory = simple_session(tmp_path, 0.1)
    path = tmp_path / finalize.finalize(tmp_path, sid).name
    if native_style:
        update_metadata(
            directory,
            speakers=[dict(id="a", name=None, provenance="unnamed", colourIndex=0)],
            transcript=dict(status="done", reference=None, model=cohere_model.MODEL_TAG),
            transcript_body=dict(
                format=portable.WORDS_FORMAT, items=[dict(speaker="a", startMs=0, endMs=90, text="word")]
            ),
            recordingDetails=dict(
                writingDown=dict(
                    wallDurationMs=200,
                    resumed=False,
                    speakerSeparation=dict(status="skipped", reason="modelsNotInstalled"),
                    transcriptStyle="clean",
                )
            ),
        )
    live = portable.read_meeting(str(path))
    manifest = live.manifest
    manifest["x"][xschema.NOTES_DOMAIN] = opaque
    with path.open("rb") as stream:
        vendor, fields = edit.comment_fields(stream)
    stage = path.with_suffix(".test-stage")
    edit.rewrite(path, stage, edit.rewrite_fields(fields, live, {}, manifest=manifest), vendor)
    edit.verify(stage)
    stage.replace(path)

    name = edit.edit_meeting(tmp_path, "Recording", sid, dict(title="First", titleSource="user"))
    assert portable.read_meeting(str(tmp_path / name)).manifest["x"][xschema.NOTES_DOMAIN] == opaque
    update_metadata(directory, title="Second", titleSource="user")
    (renamed,) = tmp_path.glob("*.opus")
    edit.verify(renamed)
    reopened = portable.read_meeting(str(renamed))
    assert reopened.manifest["x"][xschema.NOTES_DOMAIN] == opaque
    if native_style:
        assert xschema.embedded_style(reopened, reopened.default_transcript_id) == "clean"
    before = renamed.read_bytes(), (directory / "meeting.json").read_bytes()
    with pytest.raises(ValueError, match="Invalid shared notes"):
        update_metadata(directory, notes=[dict(atMs=1, text="Remember")])
    assert before == (renamed.read_bytes(), (directory / "meeting.json").read_bytes())
    with pytest.raises(ValueError, match="Invalid shared notes"):
        edit.edit_meeting(tmp_path, "Recording", sid, dict(notes=[dict(atMs=1, text="Remember")]))
    assert before == (renamed.read_bytes(), (directory / "meeting.json").read_bytes())

    root = tmp_path / "received"
    imported = import_received(renamed, root)
    update_metadata(imported.directory, title="Third", titleSource="user")
    (edited,) = LibraryScanner(root).scan().meetings
    destination = tmp_path / "exports"
    destination.mkdir()
    files = [export_meeting(edited, destination, "zirmeto")]
    with zipfile.ZipFile(export_meetings_zip([edited], destination)) as archive:
        files.append(Path(archive.extract(archive.namelist()[0], destination / "archive")))
    for path in files:
        edit.verify(path)
        assert portable.read_meeting(str(path)).manifest["x"][xschema.NOTES_DOMAIN] == opaque


@pytest.mark.parametrize("bound", [True, False])
def test_opaque_namespace_cannot_resurrect_stale_library_styles(bound):
    from zirmeto.library_v2 import xschema

    payloads = {key: key * 64 for key in "abc"}
    native = {"schema": 1, "meeting": {}, "transcriptStyles": {"b": "clean", "c": "verbatim"}}
    if bound:
        native["transcriptStylePayloads"] = dict(payloads)
    extension = {xschema.NOTES_DOMAIN: None, xschema.DOMAIN: native}
    xschema.write_styles(extension, "a", payloads, {"a": "clean", "c": "verbatim"})
    assert extension[xschema.NOTES_DOMAIN] is None
    assert xschema.read_styles(extension, "a", payloads) == {"c": "verbatim"}
    assert native["transcriptStyles"] == {"c": "verbatim"}
    assert native.get("transcriptStylePayloads") == ({"c": payloads["c"]} if bound else None)


@pytest.mark.parametrize("opaque", ["future", False, None, [1]])
@pytest.mark.parametrize("nested", [False, True])
def test_opaque_write_down_disallows_only_the_default_style(opaque, nested):
    from copy import deepcopy

    from zirmeto.library_v2 import xschema

    details = {"writingDown": opaque, "unknown": "kept"} if nested else opaque
    domain = {"recordingDetails": deepcopy(details), "transcriptStylePayloads": {"a": "a" * 64}}
    extension = {xschema.NOTES_DOMAIN: domain}
    payloads = {key: key * 64 for key in "ab"}
    xschema.write_styles(extension, "a", payloads, {"a": "clean", "b": "verbatim"})
    assert domain["recordingDetails"] == details
    assert domain["transcriptStylePayloads"] == {"b": payloads["b"]}
    assert xschema.read_styles(extension, "a", payloads) == {"b": "verbatim"}
    xschema.resolved_share_styles(domain, payloads["a"], "clean")
    assert domain == {"recordingDetails": details}


def _style_cases(name):
    rows = json.loads((Path(__file__).parent / "ux/transcription-parity/cohere-policy-vectors.json").read_bytes())[name]
    assert rows
    return rows


@pytest.mark.parametrize("case", _style_cases("portableFileCases"), ids=lambda c: c["id"])
def test_read_native_and_shared_styles(case):
    from zirmeto.library_v2 import xschema

    got = xschema.read_styles(case["x"], case["defaultId"], case["payloads"])
    assert {key: got.get(key) for key in case["payloads"]} == case["expected"]


@pytest.mark.parametrize("case", _style_cases("portableWriteCases"), ids=lambda c: c["id"])
def test_write_styles_only_in_the_current_domain(case):
    from copy import deepcopy

    from zirmeto.library_v2 import xschema

    before, after, action = case["before"], case["after"], case["action"]
    ext = deepcopy(before["x"])
    styles = xschema.read_styles(ext, before["defaultId"], before["payloads"])
    if action["op"] == "firstRename":
        ext[xschema.DOMAIN] = {"schema": 1, "meeting": {}}
    elif action["op"] == "put":
        styles[action["id"]] = action.get("style")
        if "nativeWrite" in action:
            ext[xschema.DOMAIN]["meeting"]["recordingDetails"] = {"writingDown": deepcopy(action["nativeWrite"])}
    elif action["op"] == "strip":
        ext, styles = {}, {}
    xschema.write_styles(ext, after["defaultId"], after["payloads"], styles)
    assert ext == after["x"]


def _check_single_style(meeting, style, destination, *, check_archive=False, opaque_details=None):
    import zipfile

    from zirmeto import portable
    from zirmeto.exporting import export_meeting
    from zirmeto.library_v2 import edit, xschema
    from zirmeto.zip_export import export_meetings_zip

    destination.mkdir()
    files = [export_meeting(meeting, destination, "zirmeto")]
    if check_archive:
        with zipfile.ZipFile(export_meetings_zip([meeting], destination)) as archive:
            files.append(Path(archive.extract(archive.namelist()[0], destination / "archive")))
    for path in files:
        edit.verify(path)
        document = portable.read_meeting(str(path))
        assert document.default_transcript_id == "words"
        assert xschema.embedded_style(document, "words") == style
        x = document.manifest.get("x", {})
        assert xschema.DOMAIN not in x
        shared = x.get(xschema.NOTES_DOMAIN, {})
        assert "transcriptStyles" not in shared
        digest = portable.transcript_digest(document, "words")
        assert shared.get("transcriptStylePayloads") == ({"words": digest} if style else None)
        if opaque_details is not None:
            assert shared["recordingDetails"] == opaque_details
            continue
        writing = shared.get("recordingDetails", {}).get("writingDown", {})
        assert writing.get("transcriptId") == ("words" if style else None)
        assert writing.get("transcriptStyle") == style
        if meeting.notes:
            assert shared["notes"] == list(meeting.notes)
        if meeting.extensions.get(xschema.NOTES_DOMAIN, {}).get("recovery"):
            assert shared["recovery"] == meeting.extensions[xschema.NOTES_DOMAIN]["recovery"]


@pytest.mark.parametrize("malformed", [None, "bad", {"writingDown": "bad", "unknown": "kept"}])
def test_unpublished_recording_exports_rebind_style_without_session_data(tmp_path, malformed):
    from dataclasses import replace

    from test_library import write_metadata

    from zirmeto import cohere_model, portable
    from zirmeto.library_v2 import xschema
    from zirmeto.meeting_store import atomic_json
    from zirmeto.transcription import REFERENCE

    directory = capture(tmp_path).directory
    atomic_json(
        directory / "transcript.json",
        dict(format=portable.WORDS_FORMAT, items=[dict(speaker="a", startMs=0, endMs=90, text="word")]),
    )
    write_metadata(
        directory,
        speakers=[dict(id="a", name=None, provenance="unnamed", colourIndex=0)],
        transcript=dict(status="done", reference=dict(REFERENCE), model=cohere_model.MODEL_TAG),
        recordingDetails=dict(
            writingDown=dict(
                wallDurationMs=200,
                resumed=False,
                speakerSeparation=dict(status="skipped", reason="modelsNotInstalled"),
                transcriptStyle="clean",
            )
        ),
    )
    (meeting,) = LibraryScanner(tmp_path).scan().meetings
    assert meeting.origin == "own" and meeting.published_file is None and meeting.transcript == "done"
    domain = {"recordingDetails": malformed} if malformed is not None else {}
    meeting = replace(meeting, extensions={xschema.NOTES_DOMAIN: domain})
    _check_single_style(
        meeting, "clean" if malformed is None else None, tmp_path / "out", check_archive=True, opaque_details=malformed
    )
    if malformed is not None:
        assert domain["recordingDetails"] == malformed


def test_nextcloud_styles_reach_received_and_published_details(tmp_path):
    from zirmeto import portable
    from zirmeto.capture_details import read_details
    from zirmeto.library_v2 import edit, xschema
    from zirmeto.meeting_store import update_metadata
    from zirmeto.received import import_received
    from zirmeto.strings import text

    sid, directory = simple_session(tmp_path, 0.1)
    path = tmp_path / finalize.finalize(tmp_path, sid).name
    update_metadata(
        directory,
        speakers=[dict(id="a", name=None, provenance="unnamed", colourIndex=0)],
        transcript=dict(status="done", reference=None, model="whistle"),
        transcript_body=dict(format=portable.WORDS_FORMAT, items=[dict(speaker="a", startMs=0, endMs=90, text="word")]),
    )
    live = portable.read_meeting(str(path))
    default = live.default_transcript_id
    payloads = {default: portable.transcript_digest(live, default)}
    manifest = live.manifest
    manifest["x"] = {}
    manifest["transcripts"][0]["id"] = "raw-asr"
    payloads = {"raw-asr": payloads[default]}
    default = "raw-asr"
    xschema.write_styles(manifest["x"], default, payloads, {default: "clean"})
    manifest["x"][xschema.NOTES_DOMAIN]["recovery"] = {"offsetsAssumedZero": True}
    assert xschema.DOMAIN not in manifest["x"]
    with path.open("rb") as stream:
        vendor, fields = edit.comment_fields(stream)
    for changed in (False, True):
        root = tmp_path / f"synced-{changed}"
        root.mkdir()
        target = root / path.name
        if changed:
            manifest["x"][xschema.NOTES_DOMAIN]["transcriptStylePayloads"][default] = "0" * 64
        tags = dict(CASSINI_TRANSCRIPT_IDS=default, CASSINI_TRANSCRIPT_DEFAULT=default)
        edit.rewrite(path, target, edit.rewrite_fields(fields, live, tags, manifest=manifest), vendor)
        edit.verify(target)
        (synced,) = LibraryScanner(root).scan().meetings
        received = import_received(target, tmp_path / f"received-{changed}")
        for meeting in (synced, received):
            assert meeting.embedded_style == (None if changed else "clean")
            assert dict(read_details(meeting).writing).get(text("settings.transcriptStyle")) == (
                None if changed else text("settings.transcriptStyle.clean")
            )
        _check_single_style(synced, None if changed else "clean", tmp_path / f"synced-out-{changed}")
        folder = received.directory
        update_metadata(
            folder,
            title="Edited",
            titleSource="user",
            speakers=[dict(id="b", name="Bob", provenance="user", colourIndex=1)],
            speakerMerges=[{"from": "a", "into": "b"}],
            notes=[dict(atMs=25, text="Remember")],
        )
        (edited,) = LibraryScanner(folder.parent).scan().meetings
        assert edited.words[0].speaker == "b"
        _check_single_style(edited, None if changed else "clean", tmp_path / f"merged-{changed}", check_archive=True)
        if changed:
            continue
        # A local replacement supersedes even a valid style on the copied source.
        from zirmeto import cohere_model
        from zirmeto.meeting_store import atomic_json
        from zirmeto.transcription import REFERENCE

        atomic_json(
            folder / "transcript.json",
            dict(format=portable.WORDS_FORMAT, items=[dict(speaker="b", startMs=0, endMs=90, text="new")]),
        )
        for style in ("verbatim", None):
            writing = dict(
                wallDurationMs=200, resumed=False, speakerSeparation=dict(status="skipped", reason="modelsNotInstalled")
            )
            if style:
                writing["transcriptStyle"] = style
            update_metadata(
                folder,
                transcript=dict(
                    status="done", reference=dict(REFERENCE), model=cohere_model.MODEL_TAG if style else "whistle"
                ),
                recordingDetails=dict(writingDown=writing),
            )
            (local,) = LibraryScanner(folder.parent).scan().meetings
            assert local.words[0].text == "new"
            _check_single_style(local, style, tmp_path / f"local-{style}", check_archive=True)


_EMPTY_CASES = {case["id"]: case for case in _style_cases("emptyResultCases")}


def _empty_body():
    return dict(format="cassini.words.v1", language="und", wordCount=0, items=[])


def _empty_versions(tmp_path, case_id="same-body-default", *, damage=None):
    """Overlay the UX fragments on real audio and two distinct payloads with identical bytes."""
    from copy import deepcopy

    from zirmeto import portable
    from zirmeto.library_v2 import edit, xschema
    from zirmeto.portable_writer import WORDS_MIME, chunk_set

    case = _EMPTY_CASES[case_id]
    sid, _ = simple_session(tmp_path, 0.1)
    source = tmp_path / finalize.finalize(tmp_path, sid).name
    live = portable.read_meeting(str(source))
    manifest = deepcopy(live.manifest)
    (entry,) = manifest["transcripts"]
    default = case["defaultId"]
    tags = dict(CASSINI_TRANSCRIPT_IDS=",".join(case["payloads"]), CASSINI_TRANSCRIPT_DEFAULT=default)
    manifest["transcripts"] = []
    for key, digest in case["payloads"].items():
        prefix = f"CASSINI_TX_{key.upper()}_PAYLOAD_"
        chunks, ref = chunk_set(prefix, _empty_body(), WORDS_MIME)
        assert ref["sha256"] == digest
        if damage == "body" and key == default:
            chunks[prefix + "000"] = "corrupt"
        tags.update(chunks)
        manifest["transcripts"].append(dict(entry, id=key, default=key == default, payloadRef=ref))

    extension = deepcopy(case["x"])
    if xschema.DOMAIN in extension:
        # Keep a missing status absent, even though the capture supplied one.
        native = manifest["x"][xschema.DOMAIN]
        fragment = extension[xschema.DOMAIN]
        native.update({k: v for k, v in fragment.items() if k != "meeting"})
        meeting = native["meeting"]
        meeting["transcript"] = dict(reference=None, **fragment["meeting"].get("transcript", {}))
        if "recordingDetails" in fragment["meeting"]:
            meeting["recordingDetails"] = dict(
                writingDown=dict(
                    wallDurationMs=200,
                    resumed=False,
                    speakerSeparation=dict(status="skipped", reason="modelsNotInstalled"),
                    **fragment["meeting"]["recordingDetails"]["writingDown"],
                )
            )
        if damage == "schema":
            native["schema"] = 1.0
        extension[xschema.DOMAIN] = native
    manifest["x"] = extension
    if damage == "audio":
        manifest["integrity"]["opusAudioSha256"] = "0" * 64
    with source.open("rb") as stream:
        vendor, fields = edit.comment_fields(stream)
    target = tmp_path / "synced" / source.name
    target.parent.mkdir()
    prefixes = (edit.MANIFEST_PREFIX, entry["payloadRef"]["prefix"])
    fields = edit.rewrite_fields(fields, live, tags, chunk_prefixes=prefixes, manifest=manifest)
    edit.rewrite(source, target, fields, vendor)
    if damage is None:
        doc = portable.read_meeting(str(target))
        assert portable.verify_audio(str(target), doc).state == portable.State.OK
        assert all(portable.load_words(doc, key) == [] for key in case["payloads"])
        if case_id not in ("future-library", "missing-status"):
            edit.verify(target)
    return target


@pytest.mark.parametrize("case_id", _EMPTY_CASES)
def test_empty_result_follows_only_the_verified_selected_version(tmp_path, case_id):
    from zirmeto import portable
    from zirmeto.capture_details import read_details
    from zirmeto.exporting import export_meeting
    from zirmeto.library_v2 import xschema
    from zirmeto.meeting_store import update_metadata
    from zirmeto.open_meeting import load_open_meeting
    from zirmeto.received import import_received
    from zirmeto.strings import text
    from zirmeto.transcription import should_auto_write

    case = _EMPTY_CASES[case_id]
    selected = case["selectedId"]
    expected = case["expected"].get("style")
    completed = case["expected"]["state"] == "completedNoSpeech"
    source = _empty_versions(tmp_path, case_id)
    root = tmp_path / "received"
    direct = load_open_meeting(source, root)
    assert not direct.can_write_down  # External reads never queue work against the original.
    received = import_received(source, root)
    checked = []
    if selected == case["defaultId"]:
        checked.extend((direct, received))
        assert direct.transcribed_elsewhere == received.transcribed_elsewhere == completed
        (synced,) = LibraryScanner(source.parent).scan().meetings
        native = case["x"].get(xschema.DOMAIN)
        if native is None:
            checked.append(synced)
        else:
            assert xschema.selected_style(synced) == expected
            status = native["meeting"].get("transcript", {}).get("status")
            if status not in (None, "done"):
                assert synced.transcript == status  # Explicit Library job states take precedence.
    else:
        reference = dict(kind="embedded", file=received.audio_file.name, transcriptId=selected)
        update_metadata(received.directory, transcript=dict(status="done", reference=reference))
    before = fingerprints(root)
    (rescanned,) = LibraryScanner(root).scan().meetings
    assert rescanned.can_write_down
    if completed:
        assert rescanned.metadata["transcript"]["reference"]["transcriptId"] == selected
    checked.extend((load_open_meeting(received.audio_file, root), rescanned))

    exported = export_meeting(rescanned, tmp_path / "out", "zirmeto")
    checked.append(load_open_meeting(exported, root))
    shared = portable.read_meeting(str(exported)).manifest.get("x", {}).get(xschema.NOTES_DOMAIN, {})
    if not completed:
        writing = shared.get("recordingDetails", {}).get("writingDown", {})
        assert "transcriptId" not in writing and "transcriptStyle" not in writing
        assert "transcriptStyles" not in shared and "transcriptStylePayloads" not in shared
    for meeting in checked:
        assert meeting.transcript == ("done" if completed else "none") and not meeting.words
        assert meeting.no_speech == completed and not should_auto_write(meeting, {})
        assert xschema.selected_style(meeting) == expected
        assert dict(read_details(meeting).writing_plain).get(text("settings.transcriptStyle")) == (
            text(f"settings.transcriptStyle.{expected}") if expected else None
        )
    assert fingerprints(root) == before


@pytest.mark.parametrize("damage", ["body", "audio", "schema"])
def test_empty_result_never_uses_corrupt_or_untrusted_input(tmp_path, damage):
    from zirmeto.meeting_store import atomic_json, read_metadata
    from zirmeto.open_meeting import load_open_meeting
    from zirmeto.received import import_received

    source = _empty_versions(tmp_path, "adopted-done", damage=damage)
    root = tmp_path / "received"
    received = import_received(source, root)
    for meeting in (load_open_meeting(source, root), received):
        assert meeting.transcript == ("none" if damage == "schema" else "damaged")
        assert meeting.embedded_style is None
    metadata = read_metadata(received.directory)
    metadata.update(transcript=dict(status="none", reference=None), error=None)
    atomic_json(received.directory / "meeting.json", metadata)
    (previous,) = LibraryScanner(root).scan().meetings
    assert previous.transcript == "none" and previous.embedded_style is None


@pytest.mark.parametrize("native", [False, True])
def test_empty_placeholder_clears_only_the_replaced_version_even_with_identical_bytes(tmp_path, native):
    from zirmeto import portable
    from zirmeto.library_v2 import edit, xschema
    from zirmeto.meeting_store import update_metadata

    source = _empty_versions(tmp_path, "native-bound" if native else "adopted-done")
    live = portable.read_meeting(str(source))
    (published,) = LibraryScanner(source.parent).scan().meetings
    # Even carrying over the prior recording details cannot label a new placeholder.
    changes = dict(recordingDetails=published.metadata["recordingDetails"]) if native else {}
    update_metadata(
        published.directory,
        transcript=dict(status="none", reference=None),
        transcript_body=_empty_body(),
        **changes,
    )
    edit.verify(source)
    result = portable.read_meeting(str(source))
    assert portable.transcript_digest(result, "t1") == portable.transcript_digest(live, "t1")
    assert portable.load_body(result, "t2") == _empty_body()
    extension = result.manifest["x"]
    meeting = extension[xschema.DOMAIN]["meeting"]
    domain = extension[xschema.DOMAIN if native else xschema.NOTES_DOMAIN]
    writing = (meeting if native else domain).get("recordingDetails", {}).get("writingDown", {})
    assert "transcriptId" not in writing and "transcriptStyle" not in writing
    assert domain["transcriptStyles"] == {"t2": "verbatim"}
    assert domain["transcriptStylePayloads"] == {"t2": portable.transcript_digest(live, "t2")}
    assert xschema.embedded_style(live, "t1") == "clean"


def _published_backup(meeting, path):
    import zipfile

    from zirmeto import portable
    from zirmeto.library_v2 import edit
    from zirmeto.zip_export import export_meetings_zip

    original = meeting.published_file.read_bytes()
    with zipfile.ZipFile(export_meetings_zip([meeting], path)) as archive:
        copy = Path(archive.extract(archive.namelist()[0], path / "unzip"))
    assert copy.read_bytes() == meeting.published_file.read_bytes() == original
    edit.verify(copy)
    return portable.read_meeting(str(copy))


@pytest.mark.parametrize("kind", ["native-failed", "native-running", "adopted-failed"])
@pytest.mark.parametrize("action", ["rename", "failed-retry"])
def test_saving_an_unfinished_empty_file_drops_only_the_default_style(tmp_path, monkeypatch, kind, action):
    from zirmeto import portable
    from zirmeto.library_v2 import xschema
    from zirmeto.meeting_rename import rename_meeting

    source = _empty_versions(tmp_path, kind)
    monkeypatch.setenv("ZIRMETO_LIBRARY_DIR", str(source.parent))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    (published,) = LibraryScanner(source.parent).scan().meetings
    live = _published_backup(published, tmp_path / "before")
    assert xschema.embedded_style(live, "t1") == "clean"
    assert xschema.embedded_style(live, "t1", empty_result=True) is None
    digest = portable.transcript_digest(live, "t2")
    assert digest == portable.transcript_digest(live, "t1")
    directory = published.directory
    if action == "rename":
        rename_meeting(directory, "Renamed")
    else:
        with closing(_retry_queue(source.parent)) as queue:
            assert queue._mark_queued(directory, published.transcript == "running")
            queue._failed(directory, OSError())

    (saved,) = LibraryScanner(source.parent).scan().meetings
    assert saved.transcript == (published.transcript if action == "rename" else "failed")
    _check_saved_alternate(saved, kind, digest, tmp_path)


def _check_saved_alternate(saved, kind, digest, tmp_path):
    from zirmeto import portable
    from zirmeto.library_v2 import xschema
    from zirmeto.meeting_store import read_metadata

    _check_single_style(saved, None, tmp_path / "share")
    result = _published_backup(saved, tmp_path / "after")
    for key in ("t1", "t2"):
        assert portable.load_body(result, key) == _empty_body()
    extension = result.manifest["x"]
    meeting = extension[xschema.DOMAIN]["meeting"]
    assert meeting["transcript"]["status"] == saved.transcript
    assert read_metadata(saved.directory).get("recordingDetails") == meeting.get("recordingDetails")
    native = kind.startswith("native")
    domain = extension[xschema.DOMAIN if native else xschema.NOTES_DOMAIN]
    writing = (meeting if native else domain).get("recordingDetails", {}).get("writingDown", {})
    assert "transcriptId" not in writing and "transcriptStyle" not in writing
    assert domain["transcriptStyles"] == {"t2": "verbatim"}
    assert domain["transcriptStylePayloads"] == {"t2": digest}


@pytest.mark.parametrize("kind", ["native-bound", "adopted-done"])
@pytest.mark.parametrize("outcome", ["queued", "running", "none", "failed"])
def test_unmarked_job_commits_an_empty_placeholder_over_a_done_file(tmp_path, kind, outcome):
    from zirmeto import portable
    from zirmeto.meeting_store import update_metadata

    root = _empty_versions(tmp_path, kind).parent
    (saved,) = LibraryScanner(root).scan().meetings
    assert saved.no_speech
    digest = portable.transcript_digest(_published_backup(saved, tmp_path / "before"), "t2")
    directory = saved.directory
    # Older writers can leave an active job in meeting.json without a replacement marker.
    with closing(_retry_queue(root)) as queue:
        assert queue._mark_queued(directory, False)
        phase = "queued" if outcome == "queued" else "running"
        update_metadata(directory, transient=True, transcript=dict(status=phase, reference=None))
        if outcome == phase:
            update_metadata(directory, title="Renamed", titleSource="user")
        elif outcome == "none":
            queue._finish_stop(directory, {directory}, lambda: None)
        else:
            queue._failed(directory, OSError())
    (updated,) = LibraryScanner(root).scan().meetings
    assert updated.transcript == outcome
    _check_saved_alternate(updated, kind, digest, tmp_path)


def test_stray_replacement_marker_in_an_unfinished_file_cannot_save_the_default_claim(tmp_path, monkeypatch):
    from zirmeto import portable
    from zirmeto.library_v2 import xschema

    kind = "native-running"
    monkeypatch.setitem(_EMPTY_CASES[kind]["x"][xschema.DOMAIN]["meeting"]["transcript"], "replacingDefault", True)
    root = _empty_versions(tmp_path, kind).parent
    (saved,) = LibraryScanner(root).scan().meetings
    digest = portable.transcript_digest(_published_backup(saved, tmp_path / "before"), "t2")
    with closing(_retry_queue(root)) as queue:
        queue._failed(saved.directory, OSError())
    (updated,) = LibraryScanner(root).scan().meetings
    assert updated.transcript == "failed"
    _check_saved_alternate(updated, kind, digest, tmp_path)


def test_rename_cannot_upgrade_unbound_empty_library_styles(tmp_path):
    from zirmeto import portable
    from zirmeto.library_v2 import xschema
    from zirmeto.meeting_store import update_metadata
    from zirmeto.open_meeting import load_open_meeting

    source = _empty_versions(tmp_path, "native-unbound")
    (published,) = LibraryScanner(source.parent).scan().meetings
    update_metadata(published.directory, title="New name", titleSource="user")
    (renamed,) = source.parent.glob("*.opus")
    assert load_open_meeting(renamed, tmp_path / "imported").transcript == "none"
    saved = portable.read_meeting(str(renamed)).manifest["x"][xschema.DOMAIN]
    assert "transcriptStylePayloads" not in saved
    assert saved["transcriptStyles"] == {"t1": "clean", "t2": "verbatim"}


def _old_empty_import(tmp_path):
    from zirmeto.meeting_store import atomic_json, read_metadata
    from zirmeto.received import import_one

    source = _empty_versions(tmp_path)
    root = tmp_path / "received"
    original, added = import_one(source, root)
    assert added
    # Old D12 imports dropped the reference even though the file still contains a bound style.
    metadata = read_metadata(original.directory)
    metadata["transcript"] = dict(status="none", reference=None)
    atomic_json(original.directory / "meeting.json", metadata)
    return source, original.directory


@pytest.mark.parametrize("edit", ["rename", "note", "moment", "date"])
def test_first_edit_keeps_a_recovered_empty_import(tmp_path, monkeypatch, edit):
    from zirmeto.library_v2 import xschema
    from zirmeto.meeting_date import set_started_at
    from zirmeto.meeting_rename import rename_meeting
    from zirmeto.meeting_store import read_metadata
    from zirmeto.moments import mark_meeting
    from zirmeto.recording_details import edit_recording
    from zirmeto.transcription import should_auto_write

    source, directory = _old_empty_import(tmp_path)
    monkeypatch.setenv("ZIRMETO_LIBRARY_DIR", str(directory.parent))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    scanner = LibraryScanner(directory.parent)
    (previous,) = scanner.scan().meetings
    assert previous.no_speech and read_metadata(directory)["revision"] == 0
    if edit == "rename":
        rename_meeting(directory, "New title")
    elif edit == "note":
        edit_recording(directory, notes=[dict(atMs=10, text="Remember")])
    elif edit == "moment":
        mark_meeting(directory, 12)
    else:
        set_started_at(directory, "2026-03-04T08:12:34+01:00")
    saved = read_metadata(directory)
    assert saved["revision"] == 1
    assert saved["transcript"] == previous.metadata["transcript"]
    (edited,) = scanner.scan().meetings
    assert edited.no_speech and xschema.selected_style(edited) == "clean"
    assert edited.transcribed_elsewhere and not should_auto_write(edited, {})
    assert edited.audio_file.read_bytes() == source.read_bytes()
    _check_single_style(edited, "clean", tmp_path / "out")


def _retry_queue(root):
    from types import SimpleNamespace

    from zirmeto import cohere_model
    from zirmeto.transcription import TranscriptionQueue

    models = SimpleNamespace(start_cohere=None, snapshot=lambda: dict(selected=cohere_model.MODEL_ID))
    return TranscriptionQueue(
        lambda _: None, lambda _: None, root=root, models=models, style_preference=lambda: "verbatim"
    )


def _partial_retry(directory):
    from zirmeto import recognition_cache
    from zirmeto.meeting_store import atomic_json, read_metadata
    from zirmeto.transcription import update_progress_metadata

    body = dict(
        _empty_body(), language="en", wordCount=1, items=[dict(speaker="track-original", startMs=2, endMs=8, text="um")]
    )
    atomic_json(directory / "transcript.json", body)
    for name in (recognition_cache.FILE, recognition_cache.JOURNAL_FILE):
        atomic_json(directory / name, {"partial": True})
    tx = read_metadata(directory)["transcript"]
    update_progress_metadata(
        directory,
        {"track-original": dict(id="track-original", name=None, provenance="unnamed", colourIndex=0)},
        transcript=dict(tx, status="running"),
        transient=True,
    )


def _publish_language(directory, language, *, empty=False):
    from zirmeto.meeting_store import transcript_snapshot
    from zirmeto.transcript_publish import TranscriptPublisher
    from zirmeto.transcription import REFERENCE, update_progress_metadata

    publisher = TranscriptPublisher(directory)
    speakers = {}
    if not empty:
        publisher.add([dict(startMs=0, endMs=70, text="word")], "a", 0, language)
        speakers["a"] = dict(id="a", name=None, provenance="unnamed", colourIndex=0)
    publisher.final_language(language)
    assert publisher.flush(force=True, complete=True)
    update_progress_metadata(
        directory,
        speakers,
        transcript=dict(status="done", reference=REFERENCE, model="whistle"),
        transcript_body=transcript_snapshot(directory),
    )


def _check_language(meeting, expected):
    from zirmeto.capture_details import UNKNOWN, read_details
    from zirmeto.strings import text

    report = read_details(meeting)
    label = text("details.writing.language")
    assert dict(report.writing_plain).get(label) == expected
    if report.writing or expected:
        assert f"{label}: {expected or UNKNOWN}" in report.plain_text().splitlines()


def test_published_language_follows_the_first_job_then_the_file_without_redecoding(tmp_path, monkeypatch):
    from zirmeto import portable
    from zirmeto.meeting_store import atomic_json, update_metadata
    from zirmeto.transcription import REFERENCE

    sid, directory = simple_session(tmp_path, 0.1)
    finalize.finalize(tmp_path, sid)
    scanner = LibraryScanner(tmp_path)
    atomic_json(directory / "transcript.json", dict(_empty_body(), language="en"))
    for status in ("queued", "running"):
        update_metadata(directory, transient=True, transcript=dict(status=status, reference=REFERENCE))
        _check_language(scanner.scan().meetings[0], "English")
    _publish_language(directory, "fr-CA")
    (saved,) = scanner.scan().meetings
    assert saved.words
    _check_language(saved, "French")
    atomic_json(directory / "transcript.json", dict(_empty_body(), language="de"))
    _check_language(scanner.scan().meetings[0], "French")
    shutil.rmtree(directory)
    (pruned,) = LibraryScanner(tmp_path).scan().meetings
    assert not pruned.tracks and pruned.words == saved.words

    def unexpected(*args, **kwargs):
        pytest.fail("A details refresh must not read the Ogg header or inflate a transcript")

    monkeypatch.setattr(portable, "read_header", unexpected)
    monkeypatch.setattr(portable, "load_body", unexpected)
    for _ in range(2):
        _check_language(pruned, "French")
    assert not directory.exists()


@pytest.mark.parametrize("outcome", ["cancel", "failed-cleanup"])
def test_empty_published_language_survives_an_abandoned_replacement(tmp_path, monkeypatch, outcome):
    sid, directory = simple_session(tmp_path, 0.1)
    finalize.finalize(tmp_path, sid)
    _publish_language(directory, "fr", empty=True)
    scanner = LibraryScanner(tmp_path)
    (saved,) = scanner.scan().meetings
    assert saved.no_speech
    _check_language(saved, "French")
    sidecar = directory / "transcript.json"
    with closing(_retry_queue(tmp_path)) as queue:
        assert queue._mark_queued(directory, False)
        _partial_retry(directory)
        (running,) = scanner.scan().meetings
        assert running.transcript == "running"
        assert json.loads(sidecar.read_bytes())["language"] == "en"
        _check_language(running, "French")
        if outcome == "cancel":
            queue._finish_stop(directory, {directory}, lambda: None)
        else:
            unlink = Path.unlink

            def deny(path, **kwargs):
                if path == sidecar:
                    raise OSError("Unlink denied")
                return unlink(path, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(Path, "unlink", deny)
                queue._failed(directory, OSError())
    assert sidecar.exists() == (outcome == "failed-cleanup")
    (restored,) = LibraryScanner(tmp_path).scan().meetings
    assert restored.no_speech
    _check_language(restored, "French")


@pytest.mark.parametrize(
    "case", ["valid", "nested", "invalid-type", "invalid-tag", "wrong-count", "wrong-digest", "ambiguous"]
)
def test_published_language_only_uses_the_verified_default_body(tmp_path, case):
    from zirmeto import portable
    from zirmeto.library_v2 import edit
    from zirmeto.portable_writer import WORDS_MIME, chunk_set

    path = _empty_versions(tmp_path, "native-bound")
    live = portable.read_meeting(str(path))
    manifest = live.manifest
    first, selected = manifest["transcripts"]
    first["default"] = False
    selected.update(default=True, language="es")
    # Keep a stale manifest hint and an unrelated nested language. The actual
    # language follows the items array and must come from the verified body.
    body = dict(_empty_body(), other=dict(language="de"))
    body.pop("language")
    if case != "nested":
        body["language"] = ["fr"] if case == "invalid-type" else "fr"
    if case == "invalid-tag":
        body["language"] = "fr-\nPRIVATE"
    if case == "wrong-count":
        body["wordCount"] = 4
    prefix = selected["payloadRef"]["prefix"]
    tags, selected["payloadRef"] = chunk_set(prefix, body, WORDS_MIME)
    if case == "wrong-digest":
        selected["payloadRef"]["sha256"] = "0" * 64
    if case == "ambiguous":
        # The same id on two different payloads would resolve to the first
        # entry, even though only the second is flagged as the default.
        first["id"] = selected["id"]
        first["payloadRef"], selected["payloadRef"] = selected["payloadRef"], first["payloadRef"]
    with path.open("rb") as stream:
        vendor, fields = edit.comment_fields(stream)
    fields = edit.rewrite_fields(fields, live, tags, chunk_prefixes=(edit.MANIFEST_PREFIX, prefix), manifest=manifest)
    stage = path.with_suffix(".stage")
    edit.rewrite(path, stage, fields, vendor)
    stage.replace(path)
    (meeting,) = LibraryScanner(path.parent).scan().meetings
    assert meeting.transcript == ("damaged" if case == "wrong-digest" else "done")
    _check_language(meeting, "French" if case == "valid" else None)


def test_published_language_is_bound_to_the_scanned_file(tmp_path):
    import os

    sid, directory = simple_session(tmp_path, 0.1)
    finalize.finalize(tmp_path, sid)
    _publish_language(directory, "fr")
    scanner = LibraryScanner(tmp_path)
    (old,) = scanner.scan().meetings
    _check_language(old, "French")
    _publish_language(directory, "en")
    _check_language(old, None)
    (current,) = scanner.scan().meetings
    _check_language(current, "English")
    path = current.published_file
    target = path.rename(tmp_path / "outside")
    path.symlink_to(target)
    _check_language(current, None)
    path.unlink()
    target.rename(path)
    (current,) = scanner.scan().meetings
    _check_language(current, "English")
    # Damage the audio in place while preserving the inode, length and mtime.
    info = path.stat()
    data = path.read_bytes()
    path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    _check_language(current, None)
    rows = scanner.scan().meetings
    assert next(row for row in rows if row.published_file == path).transcript == "damaged"
    for row in rows:
        _check_language(row, None)


@pytest.mark.parametrize("outcome", ["cancel", "failure"])
@pytest.mark.parametrize("kind", ["received", "native-bound", "adopted-done"])
def test_abandoned_retry_does_not_replace_empty_words_language_speakers_or_versions(tmp_path, outcome, kind):
    import zipfile

    from zirmeto import recognition_cache
    from zirmeto.capture_details import read_details
    from zirmeto.library_v2 import xschema
    from zirmeto.meeting_store import read_metadata, transcript_snapshot
    from zirmeto.strings import text
    from zirmeto.transcription import TranscriptionProgress
    from zirmeto.zip_export import export_meetings_zip

    if kind == "received":
        source, directory = _old_empty_import(tmp_path)
        root = directory.parent
    else:
        source = _empty_versions(tmp_path, kind)
        root = source.parent
        (published,) = LibraryScanner(root).scan().meetings
        directory = published.directory
    (saved,) = LibraryScanner(root).scan().meetings
    assert saved.no_speech
    label = text("details.writing.language")
    language = dict(read_details(saved).writing_plain).get(label)
    original = source.read_bytes()
    with closing(_retry_queue(root)) as queue:
        assert queue._mark_queued(directory, False)
        _partial_retry(directory)
        assert dict(read_details(saved).writing_plain).get(label) == language
        if outcome == "cancel":
            queue._finish_stop(directory, {directory}, lambda: None)
        else:
            queue._failed(directory, OSError())
        (restored,) = LibraryScanner(root).scan().meetings
        assert restored.no_speech and xschema.selected_style(restored) == xschema.selected_style(saved)
        assert dict(read_details(restored).writing_plain).get(label) == language
        assert read_metadata(directory)["speakers"] == saved.metadata["speakers"]
        assert not (directory / "transcript.json").exists()
        assert not recognition_cache.present(directory)
        with zipfile.ZipFile(export_meetings_zip([restored], tmp_path / "archive")) as archive:
            assert archive.read(archive.namelist()[0]) == original
        queue.style_preference = lambda: "clean"
        queue._set_progress(directory, TranscriptionProgress(), notify=False, reset=True)
        following, _ = queue._mark_queued(directory, False)
        assert not queue.progress_for(directory).resuming
        assert not following.words and not transcript_snapshot(directory)["items"]
        assert read_metadata(directory)["transcript"]["jobStyle"] == "clean"
        assert source.read_bytes() == original


@pytest.mark.parametrize("kind", ["native-bound", "adopted-done"])
@pytest.mark.parametrize("phase", ["queued", "running"])
@pytest.mark.parametrize("writer", ["app", "journal"])
def test_rename_during_a_replacement_keeps_the_published_result(tmp_path, kind, phase, writer):
    from zirmeto.library_v2 import edit, xschema
    from zirmeto.meeting_store import published_metadata, read_metadata, update_metadata

    root = _empty_versions(tmp_path, kind).parent
    (saved,) = LibraryScanner(root).scan().meetings
    original = _published_backup(saved, tmp_path / "before")
    directory = saved.directory
    with closing(_retry_queue(root)) as queue:
        assert queue._mark_queued(directory, False)
        if phase == "running":
            _partial_retry(directory)
        update_metadata(directory, transient=True, etaMinutes=3)
        changes = dict(title="Still saved", titleSource="user")
        if writer == "journal":
            edit.edit_meeting(root, *journal.identity_of(directory), changes)
        else:
            update_metadata(directory, **changes)
        # A concurrent edit must not publish the temporary job with the old words.
        assert read_metadata(directory)["transcript"]["status"] == phase
        assert read_metadata(directory)["etaMinutes"] == 3
        published = published_metadata(directory)
        for key in ("transcript", "etaMinutes", "error"):
            assert published[key] == saved.metadata[key]
        (renamed,) = LibraryScanner(root).scan().meetings
        backup = _published_backup(renamed, tmp_path / "during")
        for document in (original, backup):
            assert xschema.embedded_style(document, "t1", empty_result=True) == "clean"
            assert xschema.embedded_style(document, "t2", empty_result=True) == "verbatim"
        queue._failed(directory, OSError())
        (restored,) = LibraryScanner(root).scan().meetings
        assert restored.title == "Still saved" and restored.no_speech
        assert xschema.selected_style(restored) == xschema.selected_style(saved)
        assert not (directory / "transcript.json").exists()


@pytest.mark.parametrize("kind", ["sidecar", "explicit", "changed", "mismatch"])
def test_first_edit_never_promotes_a_local_or_unverified_empty_import(tmp_path, kind):
    from zirmeto.meeting_store import atomic_json, read_metadata, update_metadata

    _, directory = _old_empty_import(tmp_path)
    stored = read_metadata(directory)
    changes = {}
    if kind == "sidecar":
        atomic_json(directory / "transcript.json", _empty_body())
    elif kind == "explicit":
        changes["transcript"] = stored["transcript"]
    elif kind == "changed":
        stored["revision"] += 1
    else:
        stored["received"]["sha256"] = "0" * 64
    atomic_json(directory / "meeting.json", stored)
    edited = update_metadata(directory, title="New title", titleSource="user", **changes)
    assert edited["transcript"] == dict(status="none", reference=None)


def _saved_empty(tmp_path, kind):
    from zirmeto.meeting_store import atomic_json, update_metadata
    from zirmeto.transcription import REFERENCE

    _, directory = _old_empty_import(tmp_path)
    if kind == "received":
        return directory, None
    body = dict(_empty_body(), language="fr", extra="original")
    atomic_json(directory / "transcript.json", body)
    update_metadata(directory, transcript=dict(status="done", reference=REFERENCE))
    return directory, body


@pytest.mark.parametrize(
    "kind, blocked", [("received", "meeting.json"), ("sidecar", "meeting.json"), ("sidecar", "transcript.json")]
)
def test_interrupted_queue_preparation_keeps_the_saved_result(tmp_path, monkeypatch, kind, blocked):
    from concurrent.futures import CancelledError

    from zirmeto.meeting_store import transcript_snapshot

    directory, body = _saved_empty(tmp_path, kind)
    root = directory.parent
    real_replace = Path.replace
    error = CancelledError if blocked == "meeting.json" else OSError

    def stop(source, target):
        if target == directory / blocked:
            raise error()
        return real_replace(source, target)

    with closing(_retry_queue(root)) as queue:
        monkeypatch.setattr(Path, "replace", stop)
        with pytest.raises(error):
            queue._mark_queued(directory, False)
        if error is OSError:
            queue._failed(directory, OSError())
        (saved,) = LibraryScanner(root).scan().meetings
        assert saved.no_speech
        if kind == "sidecar":
            assert transcript_snapshot(directory) == body
        else:
            assert saved.embedded_style == "clean"
            assert not (directory / "transcript.json").exists()


def test_retry_cannot_replace_the_sidecar_if_the_rollback_record_would_be_unreadable(tmp_path, monkeypatch):
    from zirmeto import meeting_store
    from zirmeto.transcription import REFERENCE

    _, directory = _old_empty_import(tmp_path)
    body = dict(_empty_body(), extra="x" * 2048)
    meeting_store.atomic_json(directory / "transcript.json", body)
    meeting_store.update_metadata(directory, transcript=dict(status="done", reference=REFERENCE))
    path = directory / "meeting.json"
    original = path.read_bytes()
    # The body limit is larger than the metadata limit. Use a small boundary.
    monkeypatch.setattr(meeting_store, "METADATA_LIMIT", len(original) + 1024)
    with closing(_retry_queue(directory.parent)) as queue:
        with pytest.raises(ValueError, match="metadata exceeds limit"):
            queue._mark_queued(directory, False)
        queue._failed(directory, OSError())
        assert path.read_bytes() == original
        assert meeting_store.transcript_snapshot(directory) == body


@pytest.mark.parametrize("kind", ["received", "sidecar"])
def test_failed_cleanup_keeps_saved_data_and_next_retry_starts_fresh(tmp_path, monkeypatch, kind):
    from zirmeto import recognition_cache
    from zirmeto.capture_details import read_details
    from zirmeto.meeting_store import read_metadata, transcript_snapshot, update_metadata
    from zirmeto.strings import text
    from zirmeto.transcription import _retained_count

    directory, body = _saved_empty(tmp_path, kind)
    root = directory.parent
    real_unlink = Path.unlink

    def fail_cleanup(path, **kwargs):
        if path in (directory / "transcript.json", directory / recognition_cache.FILE):
            raise OSError("Unlink denied")
        return real_unlink(path, **kwargs)

    with closing(_retry_queue(root)) as queue:
        assert queue._mark_queued(directory, False)
        _partial_retry(directory)
        speaker = dict(id="custom", name="Me", provenance="user", colourIndex=1)
        update_metadata(
            directory, speakers=[*read_metadata(directory)["speakers"], speaker], title="Keep me", titleSource="user"
        )
        with monkeypatch.context() as patch:
            patch.setattr(Path, "unlink", fail_cleanup)
            queue._failed(directory, OSError())
            with pytest.raises(OSError, match="previous transcription cache"):
                queue._mark_queued(directory, False)
            queue._failed(directory, OSError())
        (saved,) = LibraryScanner(root).scan().meetings
        assert saved.no_speech and saved.title == "Keep me"
        assert saved.metadata["speakers"] == [speaker]
        language = dict(read_details(saved).writing_plain).get(text("details.writing.language"))
        if kind == "sidecar":
            assert transcript_snapshot(directory) == body
            assert language == "French"
        else:
            assert saved.embedded_style == "clean" and not language
            assert _retained_count(directory) == 1
        assert recognition_cache.present(directory)
        queue.style_preference = lambda: "clean"
        following, _ = queue._mark_queued(directory, False)
        assert not following.words and not _retained_count(directory) and not recognition_cache.present(directory)
        queue._finish_stop(directory, {directory}, lambda: None)
        if kind == "sidecar":
            assert transcript_snapshot(directory) == body
        else:
            assert not (directory / "transcript.json").exists()


def test_interrupted_rollback_leaves_replacement_resumable(tmp_path, monkeypatch):
    from zirmeto import recognition_cache
    from zirmeto.meeting_store import read_metadata
    from zirmeto.transcription import _retained_count

    _, directory = _old_empty_import(tmp_path)
    root = directory.parent
    real_replace = Path.replace

    def fail_restore(source, target):
        if target == directory / "meeting.json":
            raise OSError("No space")
        return real_replace(source, target)

    with closing(_retry_queue(root)) as queue:
        assert queue._mark_queued(directory, False)
        _partial_retry(directory)
        with monkeypatch.context() as patch:
            patch.setattr(Path, "replace", fail_restore)
            queue._failed(directory, OSError())
        assert read_metadata(directory)["transcript"]["status"] == "running"
        assert _retained_count(directory) == 1 and recognition_cache.present(directory)
        queue._finish_stop(directory, {directory}, lambda: None)
        (saved,) = LibraryScanner(root).scan().meetings
        assert saved.no_speech and saved.embedded_style == "clean" and not recognition_cache.present(directory)


@pytest.mark.parametrize("fail", [False, True])
def test_replacement_commits_recognised_speakers_with_the_words(tmp_path, monkeypatch, fail):
    from types import SimpleNamespace

    from zirmeto import transcription
    from zirmeto.meeting_store import read_metadata

    _, directory = _old_empty_import(tmp_path)
    root = directory.parent
    attempted = []

    def process_tracks(tracks, notify):
        notify(
            dict(
                type="progress",
                trackId=tracks[0]["id"],
                trackOrder=0,
                language="en",
                etaMinutes=1,
                words=[dict(startMs=0, endMs=10, text="Hello")],
            )
        )
        return dict(diagnostics=[])

    def commit(*_args, apply_names, **_kwargs):
        apply_names({"track-original": "Ada"})
        attempted.append(True)

    def fail_final(path, *args, **kwargs):
        if kwargs.get("transcript_body") is not None:
            raise OSError("No space for the final commit")
        return original(path, *args, **kwargs)

    client = SimpleNamespace(
        process_tracks=process_tracks, voiceprints=lambda *_: {"track-original": {}}, close=lambda: None
    )
    client.start = lambda: client
    models = SimpleNamespace(request=lambda *_args, **_kwargs: dict(ready=True), snapshot=lambda: dict(ready=True))
    store = SimpleNamespace(refresh=lambda: dict(readOnly=False, generation=0), commit_job=commit)
    queue = transcription.TranscriptionQueue(
        lambda _: None,
        lambda _: None,
        root=root,
        bundle=tmp_path,
        client_factory=lambda *_args, **_kwargs: client,
        diarization_models=models,
        voice_models=models,
        voice_store=store,
    )
    try:
        job = queue._mark_queued(directory, False)
        if fail:
            original = transcription.update_progress_metadata
            monkeypatch.setattr(transcription, "update_progress_metadata", fail_final)
            with pytest.raises(OSError, match="No space"):
                queue._run(*job)
            queue._failed(directory, OSError())
        else:
            queue._run(*job)
        assert attempted
        (saved,) = LibraryScanner(root).scan().meetings
        speakers = read_metadata(directory)["speakers"]
        if fail:
            assert saved.no_speech and saved.embedded_style == "clean"
            assert speakers == []
        else:
            assert [w.text for w in saved.words] == ["Hello"]
            assert [(s["name"], s["provenance"]) for s in speakers] == [("Ada", "recognised")]
    finally:
        queue.close()


@pytest.mark.parametrize("outcome", ["cancel", "failure"])
def test_legacy_empty_import_is_read_only_until_an_explicit_retry(tmp_path, outcome):
    from zirmeto.library_v2 import xschema
    from zirmeto.meeting_store import read_metadata
    from zirmeto.open_meeting import load_open_meeting
    from zirmeto.received import import_one
    from zirmeto.transcription import should_auto_write

    source, directory = _old_empty_import(tmp_path)
    root = directory.parent
    before = fingerprints(root)
    (scanned,) = LibraryScanner(root).scan().meetings
    duplicate, added = import_one(source, root)
    assert not added and duplicate.directory == directory
    for meeting in (scanned, load_open_meeting(scanned.audio_file, root), duplicate):
        assert meeting.no_speech and meeting.can_write_down and not should_auto_write(meeting, {})
        assert xschema.selected_style(meeting) == "clean"
    _check_single_style(scanned, "clean", tmp_path / "out")
    assert fingerprints(root) == before

    with closing(_retry_queue(root)) as queue:
        assert queue._mark_queued(directory, False)
        assert read_metadata(directory)["transcript"]["jobStyle"] == "verbatim"
        if outcome == "cancel":
            queue._finish_stop(directory, {directory}, lambda: None)
        else:
            queue._failed(directory, OSError())
        (restored,) = LibraryScanner(root).scan().meetings
        assert restored.no_speech and xschema.selected_style(restored) == "clean"


def test_empty_import_keeps_local_status_and_explicit_references(tmp_path):
    from zirmeto import portable
    from zirmeto.library_v2 import xschema
    from zirmeto.meeting_store import atomic_json, read_metadata
    from zirmeto.received import import_received
    from zirmeto.transcription import REFERENCE

    root = tmp_path / "received"
    original = import_received(_empty_versions(tmp_path), root)
    directory = original.directory
    metadata = read_metadata(directory)
    scanner = LibraryScanner(root)

    def check(status, reference=None, style=None, **changes):
        stored = dict(metadata, transcript=dict(status=status, reference=reference), **changes)
        atomic_json(directory / "meeting.json", stored)
        before = fingerprints(root)
        (scanned,) = scanner.scan().meetings
        assert scanned.transcript == status and xschema.selected_style(scanned) == style
        assert fingerprints(root) == before

    for status in ("queued", "running", "failed", "damaged"):
        check(status)
    check("none", revision=1)
    check("none", received=dict(metadata["received"], sha256="0" * 64))
    other = dict(kind="embedded", file=original.audio_file.name, transcriptId="t2")
    check("none", other)
    check("done", other, "verbatim")
    atomic_json(directory / "transcript.json", dict(format=portable.WORDS_FORMAT, items=[]))
    check("none")
    check("done", REFERENCE)


def test_native_word_replacement_commits_matching_bindings_and_clears_unsupported_style(tmp_path):
    from zirmeto import cohere_model, portable
    from zirmeto.library_v2 import xschema
    from zirmeto.meeting_store import read_metadata, update_metadata

    sid, directory = simple_session(tmp_path, 0.1)
    path = tmp_path / finalize.finalize(tmp_path, sid).name
    digests = []
    for word, style in (("one", "clean"), ("two", "verbatim"), ("two", None)):
        writing = dict(
            wallDurationMs=200,
            resumed=False,
            speakerSeparation=dict(status="skipped", reason="modelsNotInstalled"),
        )
        if style:
            writing["transcriptStyle"] = style
        update_metadata(
            directory,
            speakers=[dict(id="a", name=None, provenance="unnamed", colourIndex=0)],
            transcript=dict(status="done", reference=None, model=cohere_model.MODEL_TAG if style else "whistle"),
            transcript_body=dict(
                format=portable.WORDS_FORMAT, items=[dict(speaker="a", startMs=0, endMs=90, text=word)]
            ),
            recordingDetails=dict(writingDown=writing),
        )
        for edit in (False, True):
            if edit:
                update_metadata(directory, title="Saved title", titleSource="user")
                (path,) = tmp_path.glob("*.opus")
            live = portable.read_meeting(str(path))
            key = live.default_transcript_id
            digest = portable.transcript_digest(live, key)
            private = live.manifest["x"][xschema.DOMAIN]
            assert xschema.valid(private)
            assert xschema.embedded_style(live, key) == style
            assert private.get("transcriptStylePayloads") == ({key: digest} if style else None)
            assert "transcriptStyles" not in private
            details = private["meeting"]["recordingDetails"]
            assert details["writingDown"].get("transcriptId") == (key if style else None)
            assert details == read_metadata(directory)["recordingDetails"]
        digests.append(digest)
    assert digests[0] != digests[1] == digests[2]


@pytest.mark.parametrize("outcome", ["cancel", "failure"])
def test_received_no_speech_replacement_restores_sidecar(tmp_path, outcome):
    from types import SimpleNamespace

    from zirmeto import cohere_model, portable
    from zirmeto.meeting_store import atomic_json, read_metadata, update_metadata
    from zirmeto.received import import_received
    from zirmeto.transcription import REFERENCE, TranscriptionQueue

    sid, _ = simple_session(tmp_path, 0.1)
    source = tmp_path / finalize.finalize(tmp_path, sid, zone="Europe/Rome").name
    root = tmp_path / "received"
    directory = import_received(source, root).directory
    prior = dict(status="done", reference=REFERENCE, model=cohere_model.MODEL_TAG)
    details = dict(
        writingDown=dict(
            transcriptStyle="verbatim",
            wallDurationMs=200,
            resumed=False,
            speakerSeparation=dict(status="skipped", reason="modelsNotInstalled"),
        )
    )
    body = dict(format=portable.WORDS_FORMAT, language="en", items=[])
    atomic_json(directory / "transcript.json", body)
    update_metadata(directory, transcript=prior, recordingDetails=details)
    models = SimpleNamespace(start_cohere=None, snapshot=lambda: dict(selected=cohere_model.MODEL_ID))
    queue = TranscriptionQueue(lambda _: None, lambda _: None, root=root, models=models)
    try:
        assert queue._mark_queued(directory, False)
        assert read_metadata(directory)["transcript"]["jobStyle"] == "clean"
        atomic_json(
            directory / "transcript.json", dict(body, items=[dict(speaker="a", startMs=0, endMs=50, text="partial")])
        )
        if outcome == "cancel":
            queue._finish_stop(directory, {directory}, lambda: None)
        else:
            queue._failed(directory, OSError())
        restored = read_metadata(directory)
        assert json.loads((directory / "transcript.json").read_bytes()) == body
        assert restored["transcript"] == prior
        assert restored["recordingDetails"] == details
        assert LibraryScanner(root).scan().meetings[0].no_speech
    finally:
        queue.close()
