# SPDX-License-Identifier: GPL-3.0-or-later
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
    write_metadata(directory, transcript=dict(status="done", reference=REFERENCE))
    body = dict(
        format="cassini.words.v1",
        language="en",
        complete=True,
        items=[dict(speaker="mic", startMs=0, endMs=100, text="Atlas launches Friday.")],
    )
    (directory / "transcript.json").write_text(json.dumps(body))
    fake = Fake("Atlas release timeline", VALID, "Atlas Friday launch schedule")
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
    record = meeting.metadata[service.FIELD]
    assert record["model"] == fake.model["id"] and record["prompt"] == "strict-v3"
    assert record["transcriptSha256"] == meeting.payload_sha256
    assert meeting.metadata["title"] is None and meeting.metadata["titleSource"] == "meeting-window"
    assert service.controls(meeting, False, None) == ("summary.regenerate", None, True)
    monkeypatch.delenv(service.PREVIEW)
    assert not LibraryScanner(directory.parent).scan().meetings[0].local_summary


def test_rename_between_stages(ready):
    directory, fake = ready

    def rename():
        if len(fake.calls) == 1:
            update_metadata(directory, title="My title", titleSource="user")

    run(directory, rename)
    meeting = service.load(directory)
    assert meeting.title == "My title" and meeting.local_summary == VALID.strip()
    assert "title" not in meeting.metadata[service.FIELD]
    run(directory)
    assert len(fake.calls) == 3


def test_cancel_after_draft(ready):
    directory, _ = ready
    token = Event()
    with pytest.raises(CancelledError):
        run(directory, token.set, token)
    assert "markdown" not in read_metadata(directory)[service.FIELD]


def test_stale_transcript(ready):
    directory, _ = ready

    def replace_body():
        path = directory / "transcript.json"
        path.write_text(path.read_text().replace("Friday", "Tuesday"))

    with pytest.raises(CancelledError):
        run(directory, replace_body)
    current = service.load(directory)
    assert not current.local_summary and current.title == "Capture title"


def test_controls_and_resource_pressure(ready, monkeypatch):
    directory, fake = ready
    meeting = service.load(directory)
    assert service.controls(meeting, False, "missing") == ("summary.summarize", "missing", True)
    assert service.controls(meeting, True, None) == ("common.cancel", "running", True)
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
    app = service.SummaryService(directory, Mock(), lambda *args: callbacks.put(args), Mock(), lambda: False, "dev")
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
