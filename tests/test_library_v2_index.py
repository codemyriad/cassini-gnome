# SPDX-License-Identifier: GPL-3.0-or-later
# ruff: noqa: E402 - runtime-dependent fixtures follow explicit dependency checks.
"""S-12 app scanner: one row across capture/publish/recovery, without writes."""

import hashlib
import json
import shutil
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
