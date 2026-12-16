# SPDX-License-Identifier: GPL-3.0-or-later
import hashlib
import json
from concurrent.futures import CancelledError
from contextlib import nullcontext
from dataclasses import replace
from threading import Event

import pytest
from test_library import capture, write_metadata
from test_local_summary import VALID, Fake

from cassini_talk import local_summary
from cassini_talk import summary_service as service
from cassini_talk.library import LibraryScanner
from cassini_talk.meeting_store import read_metadata, update_metadata
from cassini_talk.transcription import REFERENCE


@pytest.fixture
def ready(tmp_path, monkeypatch):
    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(tmp_path))
    monkeypatch.setenv(service.PREVIEW, str(tmp_path))
    directory = capture(tmp_path).directory
    session = directory / "session.json"
    session.write_text(session.read_text().replace("Capture title", ""))
    write_metadata(directory, transcript=dict(status="done", reference=REFERENCE))
    body = dict(
        format="cassini.words.v1",
        language="en",
        complete=True,
        items=[dict(speaker="mic", startMs=0, endMs=100, text="Atlas launches Friday.")],
    )
    (directory / "transcript.json").write_text(json.dumps(body))
    fake = Fake("Atlas release timeline", VALID, "Atlas Friday launch schedule")
    fake.model = dict(fake.model, path=directory / "transcript.json")
    monkeypatch.setattr(service.inference_gate, "embedding_slot", nullcontext)
    monkeypatch.setattr(service.inference_gate, "suspended", lambda: False)
    monkeypatch.setattr(service.local_llm, "server", lambda model, stop: nullcontext(fake))
    monkeypatch.setattr(service.summary_models, "inspect_models", lambda *args: (fake.model, "", None))
    monkeypatch.setattr(local_summary, "language", lambda _: "en")
    return directory, fake


def run(directory, changed=lambda: None, token=None):
    return service.generate(directory, directory, "auto", True, token or Event(), lambda: False, changed, "dev")


def test_progressive_titles_and_reload(ready, monkeypatch):
    directory, fake = ready
    titles = []
    assert not run(directory, lambda: titles.append(service.load(directory).title))
    assert titles == ["Atlas release timeline", "Atlas Friday launch schedule"]
    meeting = LibraryScanner(directory.parent).scan().meetings[0]
    assert meeting.local_summary == VALID.strip()
    record = meeting.metadata["summary"]
    assert record["modelId"] == fake.model["id"] + "@" + hashlib.sha256(fake.model["path"].read_bytes()).hexdigest()
    assert record["promptVersion"] == "strict-v3-act"
    assert record["transcriptDigest"] == hashlib.sha256(service.transcript_text(meeting).encode()).hexdigest()
    assert meeting.metadata["titleGeneration"] == "refined" and meeting.metadata["titleSource"] == "meeting-window"
    assert service.controls(meeting, False, None) == ("summary.regenerate", None, True)
    monkeypatch.delenv(service.PREVIEW)
    assert LibraryScanner(directory.parent).scan().meetings[0].local_summary == VALID.strip()


def test_rename_between_stages(ready):
    directory, fake = ready

    def rename():
        if len(fake.calls) == 1:
            update_metadata(directory, title="My title", titleSource="user")

    run(directory, rename)
    meeting = service.load(directory)
    assert meeting.title == "My title" and meeting.local_summary == VALID.strip()
    assert "titleGeneration" not in meeting.metadata
    run(directory)
    assert len(fake.calls) == 3


def test_cancel_after_draft(ready):
    directory, _ = ready
    token = Event()
    with pytest.raises(CancelledError):
        run(directory, token.set, token)
    assert "summary" not in read_metadata(directory)
    assert read_metadata(directory)["titleGeneration"] == "instant"


def test_stale_transcript(ready):
    directory, _ = ready

    def replace_body():
        path = directory / "transcript.json"
        path.write_text(path.read_text().replace("Friday", "Tuesday"))

    with pytest.raises(CancelledError):
        run(directory, replace_body)
    current = service.load(directory)
    assert not current.local_summary and current.title == "Atlas release timeline"


def test_controls_and_resource_pressure(ready, monkeypatch):
    directory, fake = ready
    meeting = service.load(directory)
    assert service.controls(meeting, False, "missing") == ("summary.summarize", "missing", True)
    assert service.controls(meeting, True, None) == ("common.cancel", "generating", True)
    assert service.controls(replace(meeting, words=()), False, None) == ("summary.summarize", "empty", False)
    monkeypatch.setattr(service.inference_gate, "suspended", lambda: True)
    with pytest.raises(BlockingIOError):
        run(directory)
    assert not fake.calls


def test_long_transcript(ready):
    meeting = service.load(ready[0])
    source = service.transcript_text(replace(meeting, words=meeting.words * 100000))
    assert source.count("Atlas") == 100000


def test_unpublished_catalog_cannot_download(tmp_path, monkeypatch):
    from unittest.mock import Mock

    models = service.summary_models
    storage = Mock()
    monkeypatch.setattr(models, "store", storage)
    monkeypatch.setattr(models.local_llm, "probe", lambda path: models.local_llm.Hardware(4, 8))
    assert models.inspect_models(tmp_path, "auto", "dev", Event()) == (None, "missing", None)
    with pytest.raises(KeyError):
        models.download(tmp_path, "dev", Fake.model["id"], Event())
    storage.assert_not_called()


def test_download_requires_both_hashes(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    models = service.summary_models
    model = Fake.model["id"]
    name = model + ".gguf"
    pin = dict(size=10, downloadBytes=5, sha256="decoded", artifactSHA256="compressed", url="fixture")
    monkeypatch.setitem(models.PINS, model, dict(source_sha256="revision", license="test", files={name: pin}))
    storage = Mock()
    monkeypatch.setattr(models, "store", lambda *args: storage)
    artifact = SimpleNamespace(size=5, uncompressed_size=10, sha256="wrong", uncompressed_sha256="wrong", url="fixture")
    storage.fetch_manifest.return_value.model.return_value = SimpleNamespace(
        license="test", files=[SimpleNamespace(path=name, artifact=artifact)]
    )
    for field, value in (("sha256", "compressed"), ("uncompressed_sha256", "decoded")):
        with pytest.raises(ValueError):
            models.download(tmp_path, "dev", model, Event())
        storage.download.assert_not_called()
        setattr(artifact, field, value)
    models.download(tmp_path, "dev", model, Event())
    storage.download.assert_called_once()


def test_worker_cancel_and_duplicate_click(ready, monkeypatch):
    from queue import Queue
    from threading import get_ident
    from unittest.mock import Mock

    directory, _ = ready
    callbacks = Queue()
    entered = Event()
    worker_ids = []

    def backend(directory, weights, tier, automatic, token, *_args):
        worker_ids.append(get_ident())
        entered.set()
        token.wait()
        raise CancelledError

    monkeypatch.setattr(service, "generate", backend)
    app = service.SummaryService(
        directory, Mock(), lambda *args: callbacks.put(args), Mock(), lambda: False, "dev", Mock()
    )
    try:
        app.start(directory)
        app.start(directory)
        assert entered.wait(10)
        assert len(worker_ids) == 1 and worker_ids[0] != get_ident()
        app.cancel(directory)
        callback, *args = callbacks.get(timeout=10)
        callback(*args)
        assert not app.jobs and not app.errors
    finally:
        app.close()


def test_clear_during_refinement(ready):
    from cassini_talk.meeting_rename import rename_meeting, renames

    directory, fake = ready

    def clear():
        if len(fake.calls) == 1:
            meeting = service.load(directory)
            assert renames(meeting, meeting.metadata, None)
            rename_meeting(directory, "  ")

    run(directory, clear)
    meeting = service.load(directory)
    assert meeting.title_is_fallback and "titleGeneration" not in meeting.metadata
    assert meeting.local_summary and len(fake.calls) == 2


def test_speaker_rename_only_invalidates_summary(ready):
    from cassini_talk.speaker_edits import save_speakers

    directory, _ = ready
    run(directory)
    save_speakers(directory, {"mic": {"name": "Alice"}})
    meeting = service.load(directory)
    assert meeting.title == "Atlas Friday launch schedule"
    assert not meeting.local_summary


@pytest.mark.parametrize("automatic", [True, False])
@pytest.mark.parametrize("capture_title", [True, False])
def test_original_name_blocks_both_title_calls(ready, automatic, capture_title):
    directory, fake = ready
    if capture_title:
        path = directory / "session.json"
        session = json.loads(path.read_text())
        session["title"] = "Original"
        path.write_text(json.dumps(session))
    else:
        update_metadata(directory, title="Original")
    fake.responses = iter([VALID])
    service.generate(directory, directory, "auto", automatic, Event(), lambda: False, lambda: None, "dev")
    meeting = service.load(directory)
    assert meeting.title == "Original" and len(fake.calls) == 1
    assert meeting.local_summary and "titleGeneration" not in meeting.metadata


@pytest.mark.parametrize("tier", ["auto", "balanced"])
def test_installed_model_only_needs_runtime_memory(tmp_path, monkeypatch, tier):
    models = service.summary_models
    model = models.local_llm.select(models.local_llm.Hardware(9, 8))
    monkeypatch.setattr(models.shutil, "which", lambda binary: binary)
    monkeypatch.setattr(models.local_llm, "probe", lambda path: models.local_llm.Hardware(9, 1))
    assert models.inspect_models(tmp_path, tier, "dev", Event())[1] == "insufficientDisk"
    (tmp_path / (model["id"] + ".gguf")).touch()
    installed, reason, target = models.inspect_models(tmp_path, tier, "dev", Event())
    assert installed["tier"] == "balanced" and not reason and not target
    monkeypatch.setattr(models.local_llm, "probe", lambda path: models.local_llm.Hardware(1, 1))
    assert models.inspect_models(tmp_path, tier, "dev", Event())[1] == "insufficientRam"


def test_received_summary_vector(tmp_path):
    from pathlib import Path
    from shutil import copyfile
    from types import SimpleNamespace

    from cassini_talk import portable
    from cassini_talk.library_v2 import xschema

    vectors = Path(__file__).parents[1] / "ux/library-vectors/round-trip"
    expected = json.loads((vectors / "received-summary.expected.json").read_text())
    path = copyfile(vectors / "received-summary.opus", tmp_path / "received.opus")
    x = portable.read_meeting(str(path)).manifest["x"][xschema.DOMAIN]
    assert xschema.valid(x) and not xschema.valid(expected["invalidDuplicate"])
    with pytest.raises(ValueError):
        xschema.rebuild(expected["invalidDuplicate"])
    rebuilt = xschema.rebuild(x, session_exists=False)
    assert (
        xschema.private_data(rebuilt, origin=x["origin"], automatic_title=x["automaticTitle"], base=x)
        == expected["currentWriter"]
    )
    (meeting,) = LibraryScanner(tmp_path).scan().meetings
    assert meeting.title == expected["displayTitle"] and not service.title_allowed(meeting)
    assert service.transcript_text(meeting) == expected["inputTranscript"]
    assert meeting.local_summary == rebuilt["summary"]["markdown"]
    public = SimpleNamespace(summary_markdown="Public")
    assert service.projection(rebuilt, meeting.words, (), "done", public) == "Public"
    assert service.projection({}, meeting.words, meeting.speakers, "done", public) == "Public"


def test_live_title_pin():
    models = service.summary_models
    assert models.TITLE_ID == "qwen3.5-0.8b-q4_k_m"
    name = models.TITLE_ID + ".gguf"
    sha = "9f4064917fca2efcf8741db875a9c0ff0920264200dbd8dbd27e3ff63df79a28"
    decoded = "bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517"
    pin = models.PINS[models.TITLE_ID]
    assert pin["license"] == "Apache-2.0"
    assert pin["source_sha256"] == decoded
    assert pin["files"] == {
        name: dict(
            size=532517120,
            sha256=decoded,
            downloadBytes=519806807,
            artifactSHA256=sha,
            url=f"https://dist.gocassini.com/models/files/{sha}/{name}.zst",
        )
    }
    assert not models.local_llm.select(models.local_llm.Hardware(20, 20), tier=models.TITLE_ID)


@pytest.mark.parametrize(
    "response,expected",
    [
        ("Atlas Friday", "Atlas Friday"),
        ("Atlas launches 2027", "Atlas release"),
        ("Weekly team sync", "Atlas release"),
        ("Atlas launches Friday", "Atlas launches Friday"),
        ("launches Friday", "Atlas release"),
        ("Atlas launches Friday\nMore", "Atlas release"),
    ],
)
def test_normal_title_job_without_summary(ready, monkeypatch, response, expected):
    from queue import Queue
    from unittest.mock import Mock

    directory, fake = ready
    monkeypatch.delenv(service.PREVIEW)
    models = service.summary_models
    (directory / models.TITLE_ID / models.PINS[models.TITLE_ID]["source_sha256"]).mkdir(parents=True)
    update_metadata(directory, title="Atlas release", titleGeneration="instant", titleSource="meeting-window")
    fake.responses = iter([response])
    fake.model = dict(fake.model, id=models.TITLE_ID)
    monkeypatch.setattr(models, "title_status", lambda *_: models.TitleStatus(True, "", fake.model))
    monkeypatch.setattr(models, "title_resources", lambda *_: "")
    monkeypatch.setattr(models, "download", lambda *_: pytest.fail("automatic download"))
    callbacks = Queue()
    app = service.SummaryService(
        directory, None, lambda *args: callbacks.put(args), Mock(), lambda: False, "dev", Mock()
    )
    try:
        assert app.titles_only and app.tier == models.TITLE_ID
        app.start(directory, automatic=True)
        while app.jobs:
            fn, *args = callbacks.get(timeout=10)
            fn(*args)
        assert not app.errors
    finally:
        app.close()
    assert len(fake.calls) == 1 and json.loads(fake.calls[0][1])["draft"] == "Atlas release"
    meeting = service.load(directory)
    assert meeting.title == expected and not meeting.local_summary
    assert meeting.metadata["titleGeneration"] == ("instant" if expected == "Atlas release" else "refined")


@pytest.mark.parametrize(
    "title,generation",
    [(None, None), ("Atlas release", "refined"), ("2026-12-16", "instant"), ("Room A · 2026-12-16", "instant")],
)
def test_normal_title_requires_topic_draft(ready, monkeypatch, title, generation):
    directory, fake = ready
    monkeypatch.delenv(service.PREVIEW)
    models = service.summary_models
    (directory / models.TITLE_ID / models.PINS[models.TITLE_ID]["source_sha256"]).mkdir(parents=True)
    if title:
        update_metadata(directory, title=title, titleGeneration=generation, titleSource="meeting-window")
    monkeypatch.setattr(models, "title_status", lambda *_: pytest.fail("unexpected model lookup"))
    service.generate(directory, directory, models.TITLE_ID, True, Event(), lambda: False, lambda: None, "dev")
    assert not fake.calls
    assert read_metadata(directory)["title"] == title


def test_normal_title_protects_received_and_user(ready, monkeypatch):
    directory, fake = ready
    monkeypatch.delenv(service.PREVIEW)
    models = service.summary_models
    (directory / models.TITLE_ID / models.PINS[models.TITLE_ID]["source_sha256"]).mkdir(parents=True)
    monkeypatch.setattr(models, "title_status", lambda *_: pytest.fail("protected title"))
    update_metadata(directory, title="Original", titleSource="user")
    service.generate(directory, directory, models.TITLE_ID, True, Event(), lambda: False, lambda: None, "dev")
    meeting = service.load(directory)
    assert meeting.title == "Original" and not fake.calls
    assert not service.title_allowed(
        meeting, dict(titleSource="meeting-window", received=dict(originalName="Original"))
    )


def test_symlink_clear_and_job_cancellation(ready, monkeypatch):
    from unittest.mock import Mock

    directory, _ = ready
    alias = directory.parent / "alias"
    alias.symlink_to(directory, target_is_directory=True)
    app = service.SummaryService(directory, None, Mock(), Mock(), lambda: False, "dev", Mock())
    try:
        # Keep the job queued so both cancellation paths run before inference.
        submit = Mock()
        monkeypatch.setattr(app.worker, "submit", submit)
        app.start(alias)
        job = app.jobs[alias]
        title = submit.call_args.args[-1]
        service.cancel_titles(directory)
        assert title.is_set() and not job.is_set()
        service.cancel_job(directory)
        assert job.is_set()
    finally:
        app.close()


def test_removal_drains_inference(tmp_path, monkeypatch):
    from unittest.mock import Mock

    running, release, removed = Event(), Event(), Event()
    order = []

    def generate(*_args):
        running.set()
        release.wait(10)
        order.append("stopped")

    def remove(*_args):
        order.append("removed")
        removed.set()

    monkeypatch.setattr(service, "generate", generate)
    monkeypatch.setattr(service.summary_models, "remove_title", remove)
    app = service.SummaryService(tmp_path, None, Mock(), Mock(), lambda: False, "dev", Mock())
    try:
        app.start(tmp_path)
        assert running.wait(10)
        app.remove_title()
        assert app.jobs[tmp_path].is_set()
        app.start(tmp_path / "other")
        assert len(app.jobs) == 1
        release.set()
        assert removed.wait(10)
        assert order == ["stopped", "removed"]
    finally:
        release.set()
        app.close()
