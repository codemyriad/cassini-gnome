# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit D4 acquisition and D16 job-start selection, using loopback weights."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import test_model_download
from durable import Finished, durable, idle
from test_library import capture
from test_transcription import until

from zirmeto import cohere_model, parakeet_model
from zirmeto.meeting_store import read_metadata
from zirmeto.model_download import ModelStore, verify_recognizer_model
from zirmeto.model_manifest import NOTICE, RECEIPT
from zirmeto.parakeet_model import MODEL_ID, MODEL_TAG, REVISION
from zirmeto.speech_models import SpeechModels
from zirmeto.transcription import TranscriptionQueue


@pytest.fixture
def remote():
    # Explicit fixture ownership also works when pytest collected the source
    # module before this module; late plugin registration is version-dependent.
    yield from test_model_download.remote.__wrapped__()


@pytest.fixture
def model_fixture(remote, tmp_path, monkeypatch):
    remote.manifest["models"][0].update(id=MODEL_ID, source_sha256=REVISION)
    monkeypatch.setattr(
        parakeet_model,
        "FILES",
        {"weights.onnx": (len(remote.data), hashlib.sha256(remote.data).hexdigest(), len(remote.compressed))},
    )
    store = ModelStore(
        tmp_path / "models", origin=remote.origin, fixture=True, user_agent="CassiniTalk/test (GNOME; Linux; source)"
    )
    persisted, notifications = [], []
    models = SpeechModels("whistle", persisted.append, lambda: notifications.append(True), store=store)
    idle(models)
    yield models, store, remote, persisted
    models.close()
    models._thread.join(2)
    assert not models._thread.is_alive()


def downloaded(models):
    assert models.download()
    idle(models)
    assert models.snapshot()["downloaded"] and not models.snapshot()["error"]


@pytest.fixture
def installed_recognizers(tmp_path, monkeypatch):
    """Two tiny offline model revisions with real receipts and independent pins."""
    monkeypatch.delenv("ZIRMETO_COHERE_MODEL", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    store = ModelStore(user_agent="CassiniTalk/test")
    weights = {}
    for pin, name in ((parakeet_model, "weights.onnx"), (cohere_model, cohere_model.GGUF_FILENAME)):
        data, notice = pin.MODEL_ID.encode(), test_model_download.NOTICE
        sha = hashlib.sha256(data).hexdigest()
        monkeypatch.setattr(pin, "FILES", {name: (len(data), sha, len(data))})
        directory = store._directory(pin.MODEL_ID, pin.REVISION)
        directory.mkdir(parents=True)
        weights[pin] = directory / name
        weights[pin].write_bytes(data)
        (directory / NOTICE).write_bytes(notice)
        receipt = dict(
            id=pin.MODEL_ID,
            source_sha256=pin.REVISION,
            files=[dict(path=name, size=len(data), sha256=sha)],
            notice_size=len(notice),
            notice_sha256=hashlib.sha256(notice).hexdigest(),
        )
        (directory / RECEIPT).write_text(json.dumps(receipt))
    return store, weights


@pytest.mark.parametrize("pin", [cohere_model, parakeet_model])
@pytest.mark.parametrize("live", [False, True])
def test_stop_interrupts_model_lock_wait_before_child_registration(
    installed_recognizers, pin, live, tmp_path, monkeypatch
):
    store, weights = installed_recognizers
    root = tmp_path / "library"
    root.mkdir()
    directory = capture(root).directory
    models = SpeechModels(
        pin.MODEL_ID, lambda _: None, lambda: None, store=store, preference=pin.MODEL_ID, cohere_available=lambda: True
    )
    queue = TranscriptionQueue(lambda _: None, lambda _: None, root=root, bundle=tmp_path, models=models)
    entered, stopped = threading.Event(), threading.Event()
    lock = store._lock

    def waiting(*args):
        entered.set()
        return lock(*args)

    try:
        assert models.choice_for_job() == pin.MODEL_ID
        # Another process owns the revision lock through the entire Stop operation.
        with lock(pin.MODEL_ID, pin.REVISION, None):
            monkeypatch.setattr(store, "_lock", waiting)
            submit = queue.follow_recording if live else queue.enqueue
            assert submit(directory)
            durable(entered, "wait for the busy model")
            assert queue.stop(directory, stopped.set)
            durable(stopped, "finish Stop without waiting for the revision lock")
        assert not models.cancelled.is_set()
        assert models.choice_for_job() == pin.MODEL_ID and weights[pin].is_file()
    finally:
        queue.close()
        models.close()


@pytest.mark.parametrize("pin", [cohere_model, parakeet_model])
@pytest.mark.parametrize("phase", ["inspect", "start"])
def test_invalid_revision_is_removed_without_a_second_lock(installed_recognizers, pin, phase, monkeypatch):
    store, weights = installed_recognizers
    models = SpeechModels(
        pin.MODEL_ID,
        lambda _: None,
        lambda: None,
        store=store,
        preference=pin.MODEL_ID,
        cohere_available=lambda: True,
        defer_inspect=phase == "inspect",
    )
    lock, attempts = store._lock, []

    def counting(model_id, revision, cancelled):
        if model_id == pin.MODEL_ID:
            attempts.append((model_id, revision))
        return lock(model_id, revision, cancelled)

    try:
        if phase == "start":
            assert models.choice_for_job() == pin.MODEL_ID
        weights[pin].write_bytes(b"short")
        # A concurrent repair can have resumable bytes in the separate staging area.
        partial = store.root / ".downloads" / pin.MODEL_ID / pin.REVISION / "weights.part"
        partial.parent.mkdir(parents=True)
        partial.write_bytes(b"resume")
        monkeypatch.setattr(store, "_lock", counting)
        if phase == "inspect":
            models.start_inspection()
            idle(models)
        else:
            start = models.start_cohere if pin is cohere_model else models.start_parakeet
            assert start(Path("unused"), register=lambda _: pytest.fail("registered invalid weights")) is None
        # Unlocking before removal could let a concurrent installer publish a
        # good replacement, which the stale failure would then delete.
        assert attempts == [(pin.MODEL_ID, pin.REVISION)]
        assert not weights[pin].parent.exists()
        assert partial.read_bytes() == b"resume"
        assert models.choice_for_job() == "whistle"
    finally:
        models.close()


@pytest.mark.parametrize("pin", [cohere_model, parakeet_model])
def test_worker_uses_the_same_private_store_under_a_linked_data_home(installed_recognizers, pin, tmp_path, monkeypatch):
    store, weights = installed_recognizers
    alias = tmp_path / "data-home"
    alias.symlink_to(tmp_path / "data", target_is_directory=True)
    monkeypatch.setenv("XDG_DATA_HOME", str(alias))
    weight = weights[pin]
    weight.write_bytes(b"X" * weight.stat().st_size)
    directory = ModelStore(user_agent="CassiniTalk/test").pinned_directory(pin)
    assert directory == store.root / pin.MODEL_ID / pin.REVISION
    verify_recognizer_model(pin, directory)


@pytest.mark.parametrize(("lost", "other"), [(cohere_model, parakeet_model), (parakeet_model, cohere_model)])
def test_unreadable_revision_lock_does_not_hide_the_other_recognizer(installed_recognizers, lost, other):
    store, weights = installed_recognizers
    (store.root / ".locks" / (lost.MODEL_ID + "-" + lost.REVISION)).mkdir(parents=True)
    models = SpeechModels(lost.MODEL_ID, lambda _: None, lambda: None, store=store, cohere_available=lambda: True)
    try:
        assert models.choice_for_job() == other.MODEL_ID
        state = models.snapshot()
        missing, ready = (state["cohere"], state) if lost is cohere_model else (state, state["cohere"])
        assert missing["error"] and not missing["downloaded"]
        assert ready["downloaded"] and not ready["error"]
        assert all(path.is_file() for path in weights.values())
    finally:
        models.close()


@pytest.mark.parametrize("pin", [cohere_model, parakeet_model])
def test_missing_revision_keeps_resumable_download(installed_recognizers, pin):
    store, weights = installed_recognizers
    shutil.rmtree(weights[pin].parent)
    partial = store.root / ".downloads" / pin.MODEL_ID / pin.REVISION / "partial"
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"download in progress")
    models = SpeechModels(pin.MODEL_ID, lambda _: None, lambda: None, store=store, cohere_available=lambda: True)
    try:
        assert models.choice_for_job() != pin.MODEL_ID
        assert partial.read_bytes() == b"download in progress"
    finally:
        models.close()


def test_about_notice_write_failure_preserves_both_valid_revisions(installed_recognizers):
    store, weights = installed_recognizers
    notice = store.root / "NOTICE.txt"
    notice.mkdir()
    models = SpeechModels("whistle", lambda _: None, lambda: None, store=store, cohere_available=lambda: True)
    try:
        assert models.choice_for_job() == "whistle"
        state = models.snapshot()
        assert state["error"] and state["cohere"]["error"]
        assert all(path.is_file() for path in weights.values())
    finally:
        models.close()
    notice.rmdir()
    models = SpeechModels("whistle", lambda _: None, lambda: None, store=store, cohere_available=lambda: True)
    try:
        assert models.choice_for_job() == cohere_model.MODEL_ID
        assert models.snapshot()["downloaded"]
        assert notice.read_bytes() == test_model_download.NOTICE
    finally:
        models.close()


@pytest.mark.parametrize(("lost", "other"), [(cohere_model, parakeet_model), (parakeet_model, cohere_model)])
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("phase", ["startup", "remove"])
def test_second_installed_model_only_replaces_an_automatic_choice(installed_recognizers, lost, other, explicit, phase):
    store, weights = installed_recognizers
    if phase == "startup":
        weights[lost].unlink()
    persisted, changes = [], []
    preference = lost.MODEL_ID if explicit else "auto"
    models = SpeechModels(
        lost.MODEL_ID,
        persisted.append,
        lambda: changes.append(models.snapshot()),
        store=store,
        preference=preference,
        cohere_available=lambda: True,
        defer_inspect=True,
    )
    try:
        models.start_inspection()
        idle(models)
        if phase == "remove":
            assert models.choice_for_job() == (lost.MODEL_ID if explicit else cohere_model.MODEL_ID)
            assert models.remove(lost.MODEL_ID)
            idle(models)
        state = models.snapshot()
        assert not weights[lost].parent.exists() and weights[other].is_file()
        assert models.preference == preference
        assert models.choice_for_job() == ("whistle" if explicit else other.MODEL_ID)
        assert persisted == ["whistle" if explicit else other.MODEL_ID]
        missing, ready = (state["cohere"], state) if lost is cohere_model else (state, state["cohere"])
        if explicit:
            kind = "cohereNano" if lost is cohere_model else "parakeetUltra"
            reason = "invalidFallback" if phase == "startup" else "removedFallback"
            assert missing["notice"] == f"models.{kind}.{reason}"
            assert ready["notice"] is None
        else:
            kind = "cohereNano" if other is cohere_model else "parakeetUltra"
            assert ready["notice"] == f"models.{kind}.nowDefault"
            assert all("Fallback" not in (row["notice"] or "") for snap in changes for row in (snap, snap["cohere"]))
            if phase == "remove":
                assert models.remove(other.MODEL_ID)
                idle(models)
                assert models.choice_for_job() == "whistle"
                state = models.snapshot()
                last = state["cohere"] if other is cohere_model else state
                assert last["notice"] == f"models.{kind}.removedFallback"
    finally:
        models.close()


def test_unsafe_cohere_directory_does_not_prevent_parakeet_inspection(installed_recognizers):
    store, weights = installed_recognizers
    directory = weights[cohere_model].parent
    target = directory.rename(directory.with_name("external"))
    directory.symlink_to(target, target_is_directory=True)
    models = SpeechModels(
        cohere_model.MODEL_ID, lambda _: None, lambda: None, store=store, cohere_available=lambda: True
    )
    try:
        idle(models)
        assert models.choice_for_job() == MODEL_ID
        assert not models.snapshot()["cohere"]["downloaded"]
        assert directory.is_symlink() and (target / cohere_model.GGUF_FILENAME).is_file()
    finally:
        models.close()


@pytest.mark.parametrize(
    ("preference", "lost", "expected_tag"),
    [
        ("auto", cohere_model, MODEL_TAG),
        (cohere_model.MODEL_ID, cohere_model, "whistle"),
        (MODEL_ID, parakeet_model, "whistle"),
    ],
)
@pytest.mark.parametrize("removed", [False, True])
def test_model_loss_uses_the_resolved_model_for_this_and_the_next_job(
    installed_recognizers, tmp_path, preference, lost, expected_tag, removed
):
    store, weights = installed_recognizers
    started = []

    class Client:
        def __init__(self, bundle, model=None, *_args, **_kwargs):
            started.append(model.parent.name if model else "whistle")

        def start(self):
            pass

        def process_tracks(self, tracks, notify):
            return dict(diagnostics=[])

        def close(self):
            pass

    models = SpeechModels(
        lost.MODEL_ID,
        lambda _: None,
        lambda: None,
        store=store,
        preference=preference,
        cohere_available=lambda: True,
        client_factory=Client,
        cohere_client_factory=Client,
    )
    root = tmp_path / "library"
    root.mkdir()
    finished = Finished()
    queue = TranscriptionQueue(
        lambda _: None, finished, root=root, bundle=tmp_path, models=models, client_factory=Client
    )
    try:
        assert models.choice_for_job() == lost.MODEL_ID
        if removed:
            assert models.remove(lost.MODEL_ID)
            idle(models)
        else:
            weights[lost].write_bytes(b"damaged")
        for count in (1, 2):
            directory = capture(root).directory
            assert queue.enqueue(directory)
            finished.wait(count, exactly=True)
            metadata = read_metadata(directory)
            assert metadata["transcript"]["status"] == "done"
            assert metadata["transcript"]["model"] == expected_tag
            assert "transcriptStyle" not in metadata["recordingDetails"]["writingDown"]
        expected = MODEL_ID if expected_tag == MODEL_TAG else "whistle"
        assert models.choice_for_job() == expected and models.preference == preference
        assert started and set(started) == {expected}
        state = models.snapshot()
        if preference == "auto":
            assert state["notice"] == "models.parakeetUltra.nowDefault" and state["cohere"]["notice"] is None
        else:
            missing = state["cohere"] if lost is cohere_model else state
            assert missing["notice"].endswith(".removedFallback" if removed else ".invalidFallback")
    finally:
        queue.close()
        models.close()


@pytest.mark.parametrize("pin", [cohere_model, parakeet_model])
def test_installed_recognizers_do_not_rehash_weights_at_inspection_or_load(installed_recognizers, pin, monkeypatch):
    from zirmeto import cohere, parakeet

    store, weights = installed_recognizers
    weight = weights[pin]
    # A same-size edit before the first check would fail any fresh SHA-256.
    weight.write_bytes(b"X" * weight.stat().st_size)
    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "1")

    class ReachedRuntime(Exception):
        pass

    def stop_before_native_load(_path):
        raise ReachedRuntime()

    monkeypatch.setattr(cohere, "_load_native", stop_before_native_load)
    monkeypatch.setattr(parakeet, "verify_runtime", stop_before_native_load)
    recognizer = cohere.CohereTranscribe if pin is cohere_model else parakeet.Parakeet

    class Client:
        def __init__(self, _bundle, model, runtime, **_kwargs):
            assert model == weight.parent
            self.model, self.runtime = model, runtime

        def start(self):
            with pytest.raises(ReachedRuntime):
                recognizer(self.model, self.runtime)

    models = SpeechModels(
        pin.MODEL_ID,
        lambda _: None,
        lambda: None,
        store=store,
        preference=pin.MODEL_ID,
        cohere_available=lambda: True,
        client_factory=Client,
        cohere_client_factory=Client,
    )
    try:
        assert models.choice_for_job() == pin.MODEL_ID
        start = models.start_cohere if pin is cohere_model else models.start_parakeet
        assert start(Path("unused"), register=lambda _: None) is not None
        # The download store still verifies complete contents on reuse.
        assert not store.installed(pin.MODEL_ID, pin.REVISION)
    finally:
        models.close()


@pytest.mark.parametrize("pin", [cohere_model, parakeet_model])
@pytest.mark.parametrize("damage", ["pin", "missing", "truncated", "symlink", "fifo", "notice"])
def test_worker_rechecks_managed_receipt_and_safe_files(installed_recognizers, pin, damage, tmp_path):
    _, weights = installed_recognizers
    weight = weights[pin]
    directory = weight.parent
    if damage == "pin":
        receipt = json.loads((directory / RECEIPT).read_text())
        receipt["files"][0]["sha256"] = "0" * 64
        (directory / RECEIPT).write_text(json.dumps(receipt))
    elif damage == "notice":
        notice = directory / NOTICE
        notice.write_bytes(b"X" * notice.stat().st_size)
    elif damage == "truncated":
        weight.write_bytes(weight.read_bytes()[:-1])
    elif damage == "symlink":
        target = weight.rename(tmp_path / "outside")
        weight.symlink_to(target)
    else:
        weight.unlink()
        if damage == "fifo":
            os.mkfifo(weight)
    with pytest.raises(ValueError):
        verify_recognizer_model(pin, directory)


@pytest.mark.parametrize("pin", [cohere_model, parakeet_model])
def test_worker_hashes_external_model_even_with_a_copied_receipt(installed_recognizers, pin, tmp_path):
    _, weights = installed_recognizers
    weight = weights[pin]
    weight.write_bytes(b"X" * weight.stat().st_size)
    outside = shutil.copytree(weight.parent, tmp_path / "other" / pin.MODEL_ID / pin.REVISION)
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        verify_recognizer_model(pin, outside)
    if pin is cohere_model:
        # Local overrides supply a single file, even inside a managed revision.
        with pytest.raises(ValueError, match="SHA256 mismatch"):
            verify_recognizer_model(pin, weight)


def test_explicit_download_verifies_then_selects_parakeet_default(model_fixture):
    models, store, remote, persisted = model_fixture
    assert not remote.requests and not models.select(MODEL_ID)
    downloaded(models)
    assert models.snapshot()["selected"] == MODEL_ID and persisted == [MODEL_ID]
    assert models.snapshot()["notice"] == "models.parakeetUltra.nowDefault"
    assert (store.root / MODEL_ID / REVISION / "weights.onnx").read_bytes() == remote.data
    assert models.select(MODEL_ID) and persisted[-1] == MODEL_ID
    assert models.remove() and persisted[-1] == "whistle"
    assert models.snapshot()["selected"] == "whistle"
    idle(models)
    assert not (store.root / MODEL_ID / REVISION).exists()
    assert models.snapshot()["notice"] == "models.parakeetUltra.removedFallback"


def test_changed_manifest_is_rejected_before_any_weight_request(model_fixture):
    models, store, remote, _ = model_fixture
    remote.manifest["artifacts"][0]["uncompressed_sha256"] = "0" * 64
    assert models.download()
    idle(models)
    assert models.snapshot()["error"] and not models.snapshot()["downloaded"]
    assert models.snapshot()["selected"] == "whistle"
    assert [path for path, _ in remote.requests] == ["/manifest.json"]
    assert not (store.root / MODEL_ID / REVISION).exists()


def test_corrupt_weight_resets_choice_deletes_revision_and_falls_back_before_loading(model_fixture):
    models, store, _, persisted = model_fixture
    downloaded(models)
    models.select(MODEL_ID)
    (store.root / MODEL_ID / REVISION / "weights.onnx").write_bytes(b"corrupted")
    models.client_factory = lambda *_a, **_k: pytest.fail("Bad weights reached native engine")
    assert models.start_parakeet(Path("unused"), register=lambda _: pytest.fail("Registered bad engine")) is None
    assert persisted[-1] == "whistle" and models.snapshot()["notice"] == "models.parakeetUltra.invalidFallback"
    assert not (store.root / MODEL_ID / REVISION).exists()


def test_valid_weights_survive_a_runtime_start_failure(model_fixture):
    models, store, _, _ = model_fixture
    downloaded(models)
    models.select(MODEL_ID)

    class BrokenRuntime:
        def __init__(self, *_args, **_kwargs):
            pass

        def start(self):
            raise RuntimeError("Pinned runtime missing")

    models.client_factory = BrokenRuntime
    with pytest.raises(RuntimeError, match="runtime missing"):
        models.start_parakeet(Path("unused"), register=lambda _: None)
    assert (store.root / MODEL_ID / REVISION / "weights.onnx").is_file()


def test_initial_verification_is_offline_and_invalid_selection_is_reset(model_fixture):
    models, store, remote, _ = model_fixture
    downloaded(models)
    models.close()
    (store.root / MODEL_ID / REVISION / "weights.onnx").write_bytes(b"bad")
    before, persisted = len(remote.requests), []
    second = SpeechModels(MODEL_ID, persisted.append, lambda: None, store=store)
    try:
        idle(second)
        assert persisted == ["whistle"] and not second.snapshot()["downloaded"]
        assert len(remote.requests) == before and not (store.root / MODEL_ID / REVISION).exists()
    finally:
        second.close()


@pytest.mark.parametrize("first_model", ["whistle", MODEL_ID])
def test_fifo_reads_model_when_job_starts_and_remove_keeps_loaded_job(
    model_fixture, tmp_path, monkeypatch, first_model
):
    models, store, _, persisted = model_fixture
    downloaded(models)
    models.select(first_model)
    root = tmp_path / "library"
    root.mkdir()
    monkeypatch.setenv("ZIRMETO_LIBRARY_DIR", str(root))
    sessions = [capture(root), capture(root)]
    entered, release = threading.Event(), threading.Event()
    calls, finished, active = [], Finished(), set()
    committed_models = []

    class Client:
        kind = "whistle"

        def __init__(self, *_args, **_kwargs):
            self.loaded = False

        def start(self):
            assert not active, "Two speech workers overlap"
            active.add(self)
            self.loaded = True

        def close(self):
            active.discard(self)

        def process_tracks(self, tracks, notify):
            assert self.loaded
            calls.append(self.kind)
            if len(calls) == 1:
                entered.set()
                # Held while the test queues the second job and removes or
                # selects a model, durably, before release.set().
                durable(release, "the test did not release the first job")
            notify(dict(type="planned", etaMinutes=0))
            notify(
                dict(
                    type="progress",
                    trackId=tracks[0]["id"],
                    trackOrder=0,
                    language="und",
                    etaMinutes=0,
                    words=[dict(startMs=0, endMs=10, text="written")],
                )
            )
            return dict(diagnostics=[])

    class Parakeet(Client):
        kind = MODEL_ID

        def start(self):
            assert (store.root / MODEL_ID / REVISION / "weights.onnx").exists()
            super().start()

    models.client_factory = Parakeet
    queue = TranscriptionQueue(
        lambda _: None,
        finished,
        bundle=tmp_path,
        client_factory=Client,
        models=models,
        completed=committed_models.append,
    )
    try:
        assert queue.enqueue(sessions[0].directory)
        durable(entered, "the first job did not start")
        assert queue.enqueue(sessions[1].directory)
        until(lambda: (sessions[1].directory / "meeting.json").exists())
        if first_model == MODEL_ID:
            assert models.remove() and persisted[-1] == "whistle"
            idle(models)
            assert not (store.root / MODEL_ID / REVISION).exists()
            expected = [MODEL_ID, "whistle"]
        else:
            models.select(MODEL_ID)
            expected = ["whistle", MODEL_ID]
        release.set()
        finished.wait(2, exactly=True)
        assert calls == expected
        assert committed_models == [MODEL_TAG if kind == MODEL_ID else "whistle" for kind in expected]
        for session, kind in zip(sessions, expected, strict=True):
            metadata = read_metadata(session.directory)
            assert metadata["transcript"] == dict(
                status="done",
                reference=dict(kind="sidecar", file="transcript.json", format="cassini.words.v1"),
                model=MODEL_TAG if kind == MODEL_ID else "whistle",
            )
            assert json.loads((session.directory / "transcript.json").read_text())["items"][0]["text"] == "written"
    finally:
        release.set()
        queue.close()
        until(lambda: not active)


@pytest.mark.parametrize(
    ("pause", "choice", "next_model"),
    [
        ("before-load", None, cohere_model.MODEL_TAG),
        ("in-load", None, cohere_model.MODEL_TAG),
        ("before-load", "whistle", "whistle"),
        ("before-load", MODEL_ID, MODEL_TAG),
        ("removed", None, cohere_model.MODEL_TAG),
        ("damaged", None, cohere_model.MODEL_TAG),
    ],
)
def test_fifo_handles_cohere_promotion_during_parakeet_start(
    model_fixture, tmp_path, monkeypatch, pause, choice, next_model
):
    models, store, _, _ = model_fixture
    downloaded(models)
    models._change_cohere(available=True)
    local = tmp_path / cohere_model.GGUF_FILENAME
    local.write_bytes(b"cohere")
    monkeypatch.setattr(cohere_model, "FILES", {local.name: (6, hashlib.sha256(b"cohere").hexdigest(), 6)})
    monkeypatch.setenv("ZIRMETO_COHERE_MODEL", str(local))
    downloading, publish = threading.Event(), threading.Event()
    entered, resume = threading.Event(), threading.Event()

    def install():
        # Hold publication while the first queue job picks Parakeet. A local
        # pinned file lets the second job exercise the real Cohere start path.
        downloading.set()
        durable(publish, "publish the verified Cohere model")
        models._inspect_cohere()
        models._promote()

    def wait_for_promotion():
        entered.set()
        durable(resume, "resume the first job")

    start = models.start_parakeet

    def start_parakeet(bundle, *, register, **kwargs):
        if pause != "in-load":
            wait_for_promotion()
        return start(bundle, register=register, **kwargs)

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        def start(self):
            if pause == "in-load":
                wait_for_promotion()

        def is_alive(self):
            return True

        def process_tracks(self, tracks, notify):
            return dict(diagnostics=[])

        def close(self):
            pass

    monkeypatch.setattr(models, "_download_cohere", install)
    monkeypatch.setattr(models, "start_parakeet", start_parakeet)
    models.client_factory = models.cohere_client_factory = Client
    root = tmp_path / "library"
    root.mkdir()
    first, second = capture(root).directory, capture(root).directory
    finished = Finished()
    queue = TranscriptionQueue(
        lambda _: None, finished, root=root, bundle=tmp_path, models=models, client_factory=Client
    )
    try:
        assert models.download(cohere_model.MODEL_ID)
        durable(downloading, "Cohere download began")
        assert queue.enqueue(first)
        durable(entered, "the current model starts independently of the download")
        assert queue.enqueue(second)
        if choice:
            assert models.select(choice)
        publish.set()
        idle(models)
        first_model = MODEL_TAG
        if pause == "removed":
            assert models.remove()
            idle(models)
            first_model = cohere_model.MODEL_TAG
        elif pause == "damaged":
            (store.root / MODEL_ID / REVISION / "weights.onnx").write_bytes(b"bad")
            first_model = cohere_model.MODEL_TAG
        resume.set()
        finished.wait(2, exactly=True)
        results = [read_metadata(d)["transcript"] for d in (first, second)]
        assert [(tx["status"], tx["model"]) for tx in results] == [("done", first_model), ("done", next_model)]
        if pause in ("removed", "damaged"):
            assert models.snapshot()["notice"] is None
    finally:
        publish.set()
        resume.set()
        queue.close()


def test_quit_during_stalled_download_does_not_wait_for_network():
    # Keep the read blocked until AFTER the interpreter has exited. A joined
    # worker (including a non-daemon executor) cannot complete this ordering.
    script = """
import os, sys, threading
from zirmeto.speech_models import SpeechModels
class Store:
    def _directory(self, *args):
        from pathlib import Path
        return Path("/nonexistent-zirmeto-model")
    def fetch_manifest(self, **kwargs):
        fd = int(sys.argv[1])
        try:
            assert os.read(fd, 1) == b"1", "Missing pipe handshake"
            entered.set()
            os.read(fd, 1)
        except BaseException:
            import traceback
            traceback.print_exc()
            os._exit(2)
        print("The parent released the network read before exit", file=sys.stderr, flush=True)
        os._exit(2)
entered = threading.Event()
m = SpeechModels("whistle", lambda _:None, lambda:None, store=Store(), capable=lambda: False)
m._inspected.wait()
assert not m.snapshot()["busy"]
assert m.download()
entered.wait()
m.close()
assert m._thread.is_alive(), "The artificial network read must still be held"
assert m.cancelled.is_set() and m.download_cancelled.is_set()
assert not m.snapshot()["error"]
print("closed-with-download-held", flush=True)
"""
    read_fd, held_write_fd = os.pipe()
    try:
        pipe = os.fstat(held_write_fd)
        assert os.write(held_write_fd, b"1") == 1
        result = subprocess.run(
            [sys.executable, "-c", script, str(read_fd)],
            pass_fds=(read_fd,),
            capture_output=True,
            text=True,
            check=True,
            timeout=30,  # Outer hang guard, not a shutdown performance budget.
            env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src")),
        )
        still_held = os.fstat(held_write_fd)
        assert (still_held.st_dev, still_held.st_ino) == (pipe.st_dev, pipe.st_ino)
        assert result.stdout.strip() == "closed-with-download-held"
        assert "Traceback" not in result.stderr, result.stderr
    finally:
        os.close(read_fd)
        os.close(held_write_fd)


def test_remove_during_native_load_persists_fallback_without_deleting_loading_files(model_fixture):
    models, store, _, persisted = model_fixture
    downloaded(models)
    models.select(MODEL_ID)
    entered, release = threading.Event(), threading.Event()
    loaded = []
    path = store.root / MODEL_ID / REVISION / "weights.onnx"

    class LoadingClient:
        def __init__(self, *_args, **_kwargs):
            pass

        def start(self):
            entered.set()
            assert release.wait(3)
            assert path.is_file()
            loaded.append(path.read_bytes())

    models.client_factory = LoadingClient
    owner = threading.Thread(target=lambda: models.start_parakeet(Path("unused"), register=lambda _: None))
    owner.start()
    try:
        assert entered.wait(2)
        assert models.remove() and persisted[-1] == "whistle"
        assert path.is_file(), "Removal raced the in-progress native model load"
        release.set()
        owner.join(2)
        idle(models)
        assert loaded and not path.exists()
    finally:
        release.set()
        owner.join(2)


def test_cancel_explicit_download_keeps_controller_retryable(model_fixture, monkeypatch):
    models, _, _, _ = model_fixture
    entered = threading.Event()
    original = models.store.fetch_manifest

    def fetch(*, cancelled):
        entered.set()
        assert cancelled.wait(2)
        from concurrent.futures import CancelledError

        raise CancelledError()

    monkeypatch.setattr(models.store, "fetch_manifest", fetch)
    assert models.download() and entered.wait(1)
    models.cancel_download()
    idle(models)
    assert not models.snapshot()["error"] and models.snapshot()["selected"] == "whistle"
    monkeypatch.setattr(models.store, "fetch_manifest", original)
    downloaded(models)


@pytest.mark.parametrize("damage", ["receipt", "notice", "extra", "weight"])
def test_try_again_can_recover_a_damaged_published_revision(model_fixture, damage):
    models, store, _, _ = model_fixture
    downloaded(models)
    directory = store.root / MODEL_ID / REVISION
    name = {
        "receipt": ".zirmeto-model.json",
        "notice": ".zirmeto-NOTICE.txt",
        "extra": "unexpected",
        "weight": "weights.onnx",
    }[damage]
    (directory / name).write_bytes(b"damaged")
    assert models.download()
    idle(models)
    assert models.snapshot()["error"] and not models.snapshot()["downloaded"]
    assert models.snapshot()["selected"] == "whistle"
    assert not directory.exists()
    downloaded(models)
    assert store.installed(MODEL_ID, REVISION)


@pytest.mark.parametrize("damage", ["receipt", "notice", "extra"])
def test_initial_inspection_rejects_missing_attribution_or_unchecked_files(model_fixture, damage):
    models, store, _, persisted = model_fixture
    downloaded(models)
    models.close()
    directory = store.root / MODEL_ID / REVISION
    if damage == "extra":
        (directory / "unexpected").write_bytes(b"unchecked")
    else:
        (directory / {"receipt": ".zirmeto-model.json", "notice": ".zirmeto-NOTICE.txt"}[damage]).unlink()
    second = SpeechModels(MODEL_ID, persisted.append, lambda: None, store=store)
    try:
        idle(second)
        assert not second.snapshot()["downloaded"] and second.snapshot()["selected"] == "whistle"
        assert not directory.exists()
    finally:
        second.close()


def test_cancel_after_atomic_publish_keeps_completed_download_visible(model_fixture, monkeypatch):
    models, store, _, _ = model_fixture
    original = store.download

    def publish(*args, **kwargs):
        directory = original(*args, **kwargs)
        kwargs["cancelled"].set()
        return directory

    monkeypatch.setattr(store, "download", publish)
    downloaded(models)
    assert store.installed(MODEL_ID, REVISION) and models.select(MODEL_ID)
    assert models.remove()
    idle(models)
    assert not (store.root / MODEL_ID / REVISION).exists()


def test_reopening_an_installed_model_does_not_rewrite_the_about_notice(model_fixture, monkeypatch):
    models, store, _, _ = model_fixture
    downloaded(models)
    notice = store.root / "NOTICE.txt"
    assert notice.read_bytes() == test_model_download.NOTICE
    monkeypatch.setattr("zirmeto.speech_models._write", lambda *_: pytest.fail("unnecessary notice write"))
    assert models._verified() == store.root / MODEL_ID / REVISION


@pytest.mark.parametrize("damage", ["missing", "stale", "symlink", "fifo"])
def test_valid_revision_restores_about_notice_before_model_use(model_fixture, damage):
    from zirmeto.model_download import has_downloaded_models

    models, store, _, _ = model_fixture
    downloaded(models)
    models.close()
    notice = store.root / "NOTICE.txt"
    notice.unlink()
    target = store.root / "keep"
    target.write_bytes(b"untouched")
    if damage == "stale":
        notice.write_bytes(test_model_download.NOTICE + b"stale")
    elif damage == "symlink":
        notice.symlink_to(target)
    elif damage == "fifo":
        os.mkfifo(notice)
    second = SpeechModels(MODEL_ID, lambda _: None, lambda: None, store=store)
    try:
        idle(second)
        assert second.snapshot()["downloaded"] and has_downloaded_models(store.root)
        assert not notice.is_symlink() and notice.read_bytes() == test_model_download.NOTICE
        assert target.read_bytes() == b"untouched"
    finally:
        second.close()


def test_verified_startup_promotes_automatic_default(model_fixture):
    models, store, remote, _ = model_fixture
    downloaded(models)
    before = len(remote.requests)
    persisted = []
    second = SpeechModels("whistle", persisted.append, lambda: None, store=store)
    try:
        idle(second)
        assert second.snapshot()["downloaded"]
        assert second.choice_for_job() == MODEL_ID
        assert persisted == [MODEL_ID]
        assert second.snapshot()["notice"] == "models.parakeetUltra.nowDefault"
        assert len(remote.requests) == before
    finally:
        second.close()


@pytest.mark.parametrize(
    ("preference", "resolved", "expected"),
    [
        ("auto", MODEL_ID, cohere_model.MODEL_ID),
        ("whistle", "whistle", "whistle"),
        ("whistle", cohere_model.MODEL_ID, "whistle"),
        (MODEL_ID, MODEL_ID, MODEL_ID),
        (MODEL_ID, cohere_model.MODEL_ID, MODEL_ID),
        (cohere_model.MODEL_ID, cohere_model.MODEL_ID, cohere_model.MODEL_ID),
        (cohere_model.MODEL_ID, "whistle", cohere_model.MODEL_ID),
    ],
)
def test_both_recognizers_ready_preserves_explicit_choices(model_fixture, monkeypatch, preference, resolved, expected):
    models, store, remote, _ = model_fixture
    downloaded(models)
    before = len(remote.requests)
    local = store.root.parent / cohere_model.GGUF_FILENAME
    local.write_bytes(b"cohere")
    monkeypatch.setattr(cohere_model, "FILES", {local.name: (6, hashlib.sha256(b"cohere").hexdigest(), 6)})
    monkeypatch.setenv("ZIRMETO_COHERE_MODEL", str(local))
    second = SpeechModels(
        resolved, lambda _: None, lambda: None, store=store, preference=preference, cohere_available=lambda: True
    )
    try:
        idle(second)
        assert second.choice_for_job() == expected
        assert second.select(MODEL_ID)
        assert second.choice_for_job() == MODEL_ID
        assert len(remote.requests) == before
    finally:
        second.close()


def test_explicit_whistle_choice_survives_download_and_restart(model_fixture):
    models, store, _, _ = model_fixture
    preferences = []
    models.persist_preference = preferences.append
    assert models.select("whistle")
    downloaded(models)
    assert models.snapshot()["selected"] == "whistle"
    assert preferences == ["whistle"]
    second = SpeechModels("whistle", lambda _: None, lambda: None, store=store, preference=preferences[-1])
    try:
        idle(second)
        assert second.snapshot()["downloaded"]
        assert second.choice_for_job() == "whistle"
        assert second.snapshot()["notice"] is None
    finally:
        second.close()


def test_initial_verification_holds_job_choice_until_verified(model_fixture, monkeypatch):
    models, store, _, _ = model_fixture
    downloaded(models)
    entered, release, chosen = threading.Event(), threading.Event(), threading.Event()
    original = SpeechModels._verified

    def held(self):
        entered.set()
        durable(release, "release initial verification")
        return original(self)

    monkeypatch.setattr(SpeechModels, "_verified", held)
    second = SpeechModels("whistle", lambda _: None, lambda: None, store=store)
    result = []

    def choose():
        result.append(second.choice_for_job())
        chosen.set()

    waiter = threading.Thread(target=choose)
    try:
        durable(entered, "initial verification entered")
        waiter.start()
        assert not chosen.is_set()
        release.set()
        durable(chosen, "job choice after verification")
        assert result == [MODEL_ID]
        idle(second)
    finally:
        release.set()
        second.close()
        waiter.join(2)
        assert not waiter.is_alive()


def test_suggestion_refresh_is_off_thread_and_updates_when_disk_changes(model_fixture, monkeypatch):
    models, store, _, _ = model_fixture
    from durable import Changes

    from zirmeto.parakeet_suggestion import offer

    changes = Changes()
    models.changed = changes
    models.capable = lambda: True
    enough = store.disk_usage(store.root.parent)
    monkeypatch.setattr(store, "disk_usage", lambda _: enough._replace(free=0))
    models.refresh_suggestion()
    models._eligibility_thread.join(2)
    assert not models.snapshot()["suggestible"]
    entered, release = threading.Event(), threading.Event()
    caller = threading.get_ident()

    def held(_):
        assert threading.get_ident() != caller
        entered.set()
        durable(release, "release disk capability check")
        return enough._replace(free=10**15, total=10**12)

    monkeypatch.setattr(store, "disk_usage", held)
    try:
        models.refresh_suggestion()
        durable(entered, "disk check entered")
        assert not offer(models.snapshot(), False)
        release.set()
        changes.wait(lambda: offer(models.snapshot(), False))
        assert not offer(models.snapshot(), True)
    finally:
        release.set()
        models._eligibility_thread.join(2)
        assert not models._eligibility_thread.is_alive()


@pytest.mark.parametrize("installed", [True, False])
def test_legacy_whistle_choice_requires_already_verified_parakeet(model_fixture, installed):
    models, store, _, _ = model_fixture
    if installed:
        downloaded(models)
    preferences = []
    second = SpeechModels(
        "whistle",
        lambda _: None,
        lambda: None,
        store=store,
        legacy_whistle=True,
        persist_preference=preferences.append,
    )
    try:
        idle(second)
        if installed:
            assert second.snapshot()["downloaded"]
            assert second.choice_for_job() == "whistle"
            assert preferences == ["whistle"]
        else:
            assert not second.snapshot()["downloaded"]
            downloaded(second)
            assert second.choice_for_job() == MODEL_ID
            assert preferences == []
    finally:
        second.close()


def legacy_install(store, revision):
    directory = store.root / parakeet_model.LEGACY_MODEL_ID / revision
    directory.mkdir(parents=True)
    (directory / "legacy.onnx").write_bytes(b"legacy-model")
    return directory


@pytest.mark.parametrize("revision", parakeet_model.LEGACY_REVISIONS)
def test_v2_retires_only_known_legacy_installs_after_verified_publication(model_fixture, monkeypatch, revision):
    models, store, remote, persisted = model_fixture
    legacy = legacy_install(store, revision)
    unrelated = store.root / "another-model" / ("c" * 64)
    unrelated.mkdir(parents=True)
    (unrelated / "keep").write_bytes(b"unrelated")
    remove = store.remove
    retired = []

    def checked_remove(model_id, source, **kwargs):
        if model_id == parakeet_model.LEGACY_MODEL_ID:
            assert store.installed(MODEL_ID, REVISION)
            retired.append(source)
        return remove(model_id, source, **kwargs)

    monkeypatch.setattr(store, "remove", checked_remove)
    assert models.download()
    models._thread.join()  # Completion event; the suite's outer watchdog guards hangs.
    assert models.snapshot()["downloaded"] and not models.snapshot()["error"]
    assert models.choice_for_job() == MODEL_ID and persisted[-1] == MODEL_ID
    assert not legacy.exists() and revision in retired
    assert (unrelated / "keep").read_bytes() == b"unrelated"


def test_missing_or_failed_v2_download_preserves_legacy_install(model_fixture):
    models, store, remote, persisted = model_fixture
    legacy = legacy_install(store, parakeet_model.LEGACY_REVISIONS[0])
    assert not models.snapshot()["downloaded"]
    remote.mode = "truncate"
    assert models.download()
    models._thread.join()
    assert models.snapshot()["error"] and not models.snapshot()["downloaded"]
    assert (legacy / "legacy.onnx").read_bytes() == b"legacy-model"


def test_verified_v2_startup_retires_legacy_offline_and_resolves_old_preference(model_fixture):
    models, store, remote, persisted = model_fixture
    assert models.download()
    models._thread.join()
    legacy = legacy_install(store, parakeet_model.LEGACY_REVISIONS[0])
    models.close()
    before = len(remote.requests)
    replacement = SpeechModels(
        parakeet_model.LEGACY_MODEL_ID,
        persisted.append,
        lambda: None,
        store=store,
        preference=parakeet_model.LEGACY_MODEL_ID,
    )
    try:
        replacement._thread.join()
        assert replacement.snapshot()["downloaded"] and replacement.choice_for_job() == MODEL_ID
        assert not legacy.exists() and len(remote.requests) == before
    finally:
        replacement.close()


def test_invalid_v2_startup_keeps_legacy_model(model_fixture):
    models, store, remote, persisted = model_fixture
    assert models.download()
    models._thread.join()
    legacy = legacy_install(store, parakeet_model.LEGACY_REVISIONS[0])
    (store.root / MODEL_ID / REVISION / "weights.onnx").write_bytes(b"corrupt")
    models.close()
    replacement = SpeechModels(MODEL_ID, persisted.append, lambda: None, store=store)
    try:
        replacement._thread.join()
        assert replacement.choice_for_job() == "whistle" and not replacement.snapshot()["downloaded"]
        assert (legacy / "legacy.onnx").read_bytes() == b"legacy-model"
    finally:
        replacement.close()


def test_legacy_cleanup_failure_keeps_verified_v2_usable_and_retries_at_startup(model_fixture, monkeypatch):
    models, store, remote, persisted = model_fixture
    legacy = legacy_install(store, parakeet_model.LEGACY_REVISIONS[0])
    remove = store.remove

    def denied(model_id, source, **kwargs):
        if model_id == parakeet_model.LEGACY_MODEL_ID:
            raise PermissionError("fixture: legacy directory is read-only")
        return remove(model_id, source, **kwargs)

    monkeypatch.setattr(store, "remove", denied)
    assert models.download()
    models._thread.join()
    assert models.snapshot()["downloaded"] and not models.snapshot()["error"]
    assert models.choice_for_job() == MODEL_ID and legacy.exists()
    models.close()
    monkeypatch.setattr(store, "remove", remove)
    before = len(remote.requests)
    replacement = SpeechModels(MODEL_ID, persisted.append, lambda: None, store=store)
    try:
        replacement._thread.join()
        assert replacement.choice_for_job() == MODEL_ID and not legacy.exists()
        assert len(remote.requests) == before
    finally:
        replacement.close()


def test_deferred_inspection_waits_for_startup_or_job_demand_and_serializes_models(model_fixture, tmp_path):
    from zirmeto.diarization_models import DiarizationModels
    from zirmeto.voice_models import VoiceModels

    models, store, _remote, persisted = model_fixture
    models.close()

    speech = SpeechModels("whistle", persisted.append, lambda: None, store=store, defer_inspect=True)
    diar = DiarizationModels(tmp_path / "bundle", lambda: None, store=store, defer_inspect=True)
    voice = VoiceModels(tmp_path / "bundle", lambda: None, store=store, defer_inspect=True)
    try:
        for item in (speech, diar, voice):
            assert item._thread is None
            assert item._inspect_started is False
            assert item.snapshot()["busy"] is True

        active_lock = threading.Lock()
        active = 0
        max_active = 0
        order = []

        def wrap_inspect(name, target):
            original = target._inspect

            def tracked():
                nonlocal active, max_active
                with active_lock:
                    active += 1
                    max_active = max(max_active, active)
                    order.append(name)
                try:
                    return original()
                finally:
                    with active_lock:
                        active -= 1

            target._inspect = tracked

        wrap_inspect("speech", speech)
        wrap_inspect("diarization", diar)
        wrap_inspect("voice", voice)

        for item in (speech, diar, voice):
            item.wait_inspected()

        assert order == ["speech", "diarization", "voice"]
        assert max_active == 1
        assert all(not item.snapshot()["busy"] for item in (speech, diar, voice))

        # On-demand callers before startup completion also trigger deferred inspection automatically.
        early_speech = SpeechModels("whistle", persisted.append, lambda: None, store=store, defer_inspect=True)
        early_diar = DiarizationModels(tmp_path / "bundle", lambda: None, store=store, defer_inspect=True)
        try:
            assert early_speech._thread is None and early_diar._thread is None
            assert early_speech.choice_for_job() == "whistle"
            assert early_diar.request(tmp_path, origin="own") is None
            assert not early_speech.snapshot()["busy"] and not early_diar.snapshot()["busy"]
        finally:
            early_speech.close()
            early_diar.close()
    finally:
        speech.close()
        diar.close()
        voice.close()
