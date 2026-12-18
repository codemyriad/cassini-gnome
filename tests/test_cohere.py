# SPDX-License-Identifier: GPL-3.0-or-later
"""Deterministic offline unit tests for D-1288 Cohere Transcribe 2 Nano Q4_K_M integration."""

import ctypes as C
import hashlib
import os
import runpy
import threading
from concurrent.futures import CancelledError
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_model_download
from durable import idle

from zirmeto import cohere, cohere_abi, cohere_model, recognition_cache, speech_threads
from zirmeto.i18n import LANGUAGES, using_language
from zirmeto.model_download import ModelStore
from zirmeto.speech_models import SpeechModels
from zirmeto.strings import text
from zirmeto.transcription import recognition_cache_model


class FakeTranscribeAPI:
    """Deterministic in-memory stub of handy-computer/transcribe.cpp 0.6.0 C API."""

    def __init__(
        self, *, run_status=cohere_abi.TRANSCRIBE_OK, words=None, full_text=b"Hello world.", detected_lang=b"en"
    ):
        self.run_status = run_status
        self.words = list(words if words is not None else [(120, 460, b"Hello"), (470, 910, b"world.")])
        self.full_text = full_text
        self.detected_lang = detected_lang
        self.load_calls = []
        self.session_calls = []
        self.run_calls = []
        self.freed_sessions = 0
        self.freed_models = 0
        self.active_runs = 0
        self.max_concurrent_runs = 0
        self.on_run = None

    def transcribe_version_commit(self):
        return b"fcdf11ce+zirmeto-cjk1"

    def transcribe_version(self):
        return b"0.6.0"

    def transcribe_status_string(self, status):
        return f"status-{status}".encode()

    def transcribe_model_load_params_init(self, params_ptr):
        params = params_ptr._obj
        params.struct_size = C.sizeof(cohere_abi.TranscribeModelLoadParams)
        params.backend = cohere_abi.TRANSCRIBE_BACKEND_AUTO
        params.no_mmap = False
        params.metadata_only = False

    def transcribe_model_load_file(self, path, params_ptr, out_model_ptr):
        params = params_ptr._obj
        self.load_calls.append((path, params.backend, params.no_mmap))
        out_model_ptr._obj.value = 0x1001
        return cohere_abi.TRANSCRIBE_OK

    def transcribe_model_free(self, _model):
        self.freed_models += 1

    def transcribe_session_params_init(self, params_ptr):
        params = params_ptr._obj
        params.struct_size = C.sizeof(cohere_abi.TranscribeSessionParams)
        params.n_threads = 0
        params.kv_type = cohere_abi.TRANSCRIBE_KV_TYPE_AUTO
        params.n_ctx = 0

    def transcribe_session_init(self, _model, params_ptr, out_session_ptr):
        params = params_ptr._obj
        self.session_calls.append((params.n_threads, params.kv_type, params.n_ctx))
        out_session_ptr._obj.value = 0x2002
        return cohere_abi.TRANSCRIBE_OK

    def transcribe_session_free(self, _session):
        self.freed_sessions += 1

    def transcribe_run_params_init(self, params_ptr):
        params = params_ptr._obj
        params.struct_size = C.sizeof(cohere_abi.TranscribeRunParams)
        params.task = cohere_abi.TRANSCRIBE_TASK_TRANSCRIBE
        params.timestamps = cohere_abi.TRANSCRIBE_TIMESTAMPS_AUTO
        params.transcript_style = cohere_abi.TRANSCRIBE_TRANSCRIPT_STYLE_DEFAULT
        params.language = None

    def transcribe_run(self, _session, _pcm, n_samples, params_ptr):
        params = params_ptr._obj
        self.active_runs += 1
        self.max_concurrent_runs = max(self.max_concurrent_runs, self.active_runs)
        try:
            if self.on_run is not None:
                self.on_run()
            self.run_calls.append((n_samples, params.timestamps, params.language, params.transcript_style))
            return self.run_status
        finally:
            self.active_runs -= 1

    def transcribe_full_text(self, _session):
        return self.full_text

    def transcribe_detected_language(self, _session):
        return self.detected_lang

    def transcribe_n_words(self, _session):
        return len(self.words)

    def transcribe_word_init(self, word_ptr):
        word = word_ptr._obj
        word.struct_size = C.sizeof(cohere_abi.TranscribeWord)
        word.t0_ms = 0
        word.t1_ms = 0
        word.text = None

    def transcribe_get_word(self, _session, index, word_ptr):
        t0_ms, t1_ms, raw = self.words[index]
        word = word_ptr._obj
        word.t0_ms = t0_ms
        word.t1_ms = t1_ms
        word.text = raw
        return cohere_abi.TRANSCRIBE_OK


@pytest.fixture
def remote():
    yield from test_model_download.remote.__wrapped__()


def test_cohere_model_pin_matches_d1287_contract():
    assert cohere_model.MODEL_ID == "cohere-transcribe-2-nano-q4km-v1"
    assert cohere_model.GGUF_FILENAME == "cohere-transcribe-2.0-nano-Q4_K_M.gguf"
    assert cohere_model.REVISION == "96685bb54510d43e6cd7c729d02931a232466721cc4de3cec5d5d4f3438bcf81"
    assert cohere_model.INSTALLED_BYTES == 334728224
    assert cohere_model.DOWNLOAD_BYTES == 297453684
    assert cohere_model.ARTIFACT_SHA256 == "6cd765b832c189f93eedbc28c309ec7e38c057d359ca43e955660237a2848ef7"
    assert (
        cohere_model.ARTIFACT_KEY
        == "models/files/6cd765b832c189f93eedbc28c309ec7e38c057d359ca43e955660237a2848ef7/cohere-transcribe-2.0-nano-Q4_K_M.gguf.zst"
    )
    assert (
        cohere_model.DOWNLOAD_URL
        == "https://dist.gocassini.com/models/files/6cd765b832c189f93eedbc28c309ec7e38c057d359ca43e955660237a2848ef7/cohere-transcribe-2.0-nano-Q4_K_M.gguf.zst"
    )
    assert cohere_model.PIN["license"] == "Apache-2.0"
    assert len(cohere_model.SUPPORTED_LANGUAGES) == 14
    assert {"ar", "el", "ja", "ko", "vi", "zh"}.issubset(cohere_model.SUPPORTED_LANGUAGES)


def test_cohere_model_verify_rejects_bad_size_sha_and_symlink(tmp_path, monkeypatch):
    payload = b"gguf-poc-bytes"
    sha = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(cohere_model, "FILES", {cohere_model.GGUF_FILENAME: (len(payload), sha, len(payload))})

    valid = tmp_path / cohere_model.GGUF_FILENAME
    valid.write_bytes(payload)
    sig = cohere_model.verify_model(tmp_path)
    assert sig[0][0] == cohere_model.GGUF_FILENAME

    bad_sha = tmp_path / "bad_sha.gguf"
    bad_sha.write_bytes(b"X" * len(payload))
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        cohere_model.verify_model(bad_sha)

    bad_size = tmp_path / "bad_size.gguf"
    bad_size.write_bytes(b"short")
    with pytest.raises(ValueError, match="size mismatch"):
        cohere_model.verify_model(bad_size)

    link = tmp_path / "link.gguf"
    link.symlink_to(valid)
    with pytest.raises((OSError, ValueError)):
        cohere_model.verify_model(link)


def test_external_gguf_still_checks_sha_and_cancellation(tmp_path, monkeypatch):
    data = b"model"
    gguf = tmp_path / cohere_model.GGUF_FILENAME
    gguf.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(cohere_model, "FILES", {gguf.name: (len(data), sha, len(data))})
    cohere_model.verify_model(gguf)
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(CancelledError):
        cohere_model.verify_model(gguf, cancelled=cancelled)

    # A same-size replacement with a restored mtime still invalidates the digest.
    before = gguf.stat()
    replacement = tmp_path / "replacement"
    replacement.write_bytes(b"other")
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    replacement.replace(gguf)
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        cohere_model.verify_model(gguf)


def test_worker_benchmark_authenticates_then_uses_isolated_installation(tmp_path, monkeypatch):
    from zirmeto.model_download import verify_recognizer_model

    benchmark = runpy.run_path(str(Path(__file__).parents[1] / "tools/cohere-final/benchmark.py"))
    gguf = tmp_path / "external.gguf"
    gguf.write_bytes(b"model")
    monkeypatch.setattr(
        cohere_model, "FILES", {cohere_model.GGUF_FILENAME: (5, hashlib.sha256(b"model").hexdigest(), 5)}
    )
    monkeypatch.setenv("ZIRMETO_COHERE_MODEL", str(gguf))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "live"))
    store = benchmark["prepare_worker_store"](gguf, tmp_path / "isolated")
    assert not (tmp_path / "live").exists()
    assert (store.root / "NOTICE.txt").stat().st_size > 0
    assert cohere_model.local_override_path() is None
    directory = store.pinned_directory(cohere_model)
    assert directory == cohere_model.model_path()
    verify_recognizer_model(cohere_model, directory)
    store.remove(cohere_model.MODEL_ID, cohere_model.REVISION)
    assert gguf.read_bytes() == b"model"

    gguf.write_bytes(b"other")
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        benchmark["prepare_worker_store"](gguf, tmp_path / "bad")


def test_cohere_counts_only_physical_cores_in_the_worker_cpuset(tmp_path, monkeypatch):
    for logical in range(16):
        topo = tmp_path / f"cpu{logical}" / "topology"
        topo.mkdir(parents=True)
        (topo / "core_id").write_text(f"{logical % 8}\n")
        (topo / "physical_package_id").write_text("0\n")
    monkeypatch.setattr(speech_threads.os, "cpu_count", lambda: 16)
    monkeypatch.setattr(speech_threads, "_cgroup_cpu_limit", lambda: None)
    monkeypatch.setattr(speech_threads, "_affinity", lambda: set(range(16)))
    assert speech_threads.physical_cores(tmp_path) == 8
    assert speech_threads.physical_cores(tmp_path / "missing") == 4
    monkeypatch.setattr(speech_threads, "_affinity", lambda: {2, 3, 10, 11})
    assert speech_threads.physical_cores(tmp_path) == 2
    monkeypatch.setattr(speech_threads, "_cgroup_cpu_limit", lambda: 1)
    assert speech_threads.physical_cores(tmp_path) == 1


@pytest.mark.parametrize(
    "cores,logical,expected",
    [(1, 2, 1), (2, 4, 2), (4, 8, 4), (5, 5, 4), (6, 6, 4), (6, 12, 6), (8, 8, 6), (8, 16, 8), (64, 64, 8)],
)
def test_cohere_threads_reserve_headroom_on_larger_cpus(monkeypatch, cores, logical, expected):
    monkeypatch.setattr(speech_threads, "physical_cores", lambda: cores)
    monkeypatch.setattr(speech_threads, "available_cpus", lambda: logical)
    assert speech_threads.cohere_threads() == expected


@pytest.mark.parametrize("requested,expected", [(None, 6), (12, 6), (3, 3), (0, 1)])
def test_cohere_session_uses_worker_budget(monkeypatch, tmp_path, requested, expected):
    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "1")
    monkeypatch.setattr(speech_threads, "physical_cores", lambda: 8)
    monkeypatch.setattr(speech_threads, "available_cpus", lambda: 8)
    api = FakeTranscribeAPI()
    engine = cohere.CohereTranscribe(tmp_path, verify=False, n_threads=requested, api=api)
    try:
        assert engine.n_threads == api.session_calls[0][0] == expected
    finally:
        engine.close()


def test_cohere_adapter_transcribe_words_language_and_partials(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "1")
    fake_gguf = tmp_path / cohere_model.GGUF_FILENAME
    fake_gguf.write_bytes(b"fake")
    api = FakeTranscribeAPI()
    monkeypatch.setattr(speech_threads, "physical_cores", lambda: 4)

    engine = cohere.CohereTranscribe(fake_gguf, verify=False, n_threads=12, api=api)
    try:
        # Even if the caller passes 12, keep this four-core worker within budget.
        assert engine.n_threads == 4
        assert api.load_calls[0][1:] == (cohere_abi.TRANSCRIBE_BACKEND_CPU, False)
        assert api.session_calls[0][0] == 4

        pcm = np.zeros(16000, dtype=np.float32)
        result = engine.transcribe(pcm, language="en-US", word_timestamps=True)
        assert result == {
            "text": "Hello world.",
            "language": "en",
            "words": [
                {"start": 0.12, "end": 0.46, "word": "Hello"},
                {"start": 0.47, "end": 0.91, "word": "world."},
            ],
        }
        assert api.run_calls[-1] == (
            16000,
            cohere_abi.TRANSCRIBE_TIMESTAMPS_WORD,
            b"en",
            cohere_abi.TRANSCRIBE_TRANSCRIPT_STYLE_CLEAN,
        )

        # Unsupported language falls back to NULL (autodetect).
        engine.transcribe(pcm, language="fi-FI", word_timestamps=True)
        assert api.run_calls[-1][2] is None

        # Result-bearing partial transcript codes (18 and 19) return partial words instead of raising.
        for code in (cohere_abi.TRANSCRIBE_ERR_OUTPUT_TRUNCATED, cohere_abi.TRANSCRIBE_ERR_OUTPUT_REPETITION):
            api.run_status = code
            partial = engine.transcribe(pcm, language="ja", word_timestamps=True)
            assert partial["text"] == "Hello world."
            assert len(partial["words"]) == 2

        # Hard error raises RuntimeError.
        api.run_status = cohere_abi.TRANSCRIBE_ERR_OOM
        with pytest.raises(RuntimeError, match="status-7"):
            engine.transcribe(pcm)
    finally:
        engine.close()
        engine.close()  # idempotent
    assert api.freed_sessions == 1 and api.freed_models == 1
    with pytest.raises(RuntimeError, match="closed"):
        engine.transcribe(np.zeros(1600, dtype=np.float32))


def test_cohere_adapter_serializes_concurrent_runs(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "1")
    fake_gguf = tmp_path / cohere_model.GGUF_FILENAME
    fake_gguf.write_bytes(b"fake")
    entered = threading.Event()
    release = threading.Event()
    api = FakeTranscribeAPI()

    def hold_first_run():
        if not entered.is_set():
            entered.set()
            assert release.wait(5), "first transcribe_run was not released"

    api.on_run = hold_first_run
    engine = cohere.CohereTranscribe(fake_gguf, verify=False, api=api)

    class ObservingLock:
        def __init__(self, inner):
            self._inner = inner
            self.contended = threading.Event()
            self.contentions = 0

        def __enter__(self):
            if not self._inner.acquire(blocking=False):
                self.contentions += 1
                self.contended.set()
                self._inner.acquire()
            return self

        def __exit__(self, *exc):
            self._inner.release()

    lock = ObservingLock(engine._run_lock)
    engine._run_lock = lock
    pcm = np.zeros(1600, dtype=np.float32)
    errors = []

    def worker():
        try:
            engine.transcribe(pcm)
        except Exception as exc:
            errors.append(exc)

    first = threading.Thread(target=worker)
    others = [threading.Thread(target=worker) for _ in range(2)]
    try:
        first.start()
        assert entered.wait(5), "first worker did not enter transcribe_run"
        for t in others:
            t.start()
        assert lock.contended.wait(5), "concurrent worker did not contend on _run_lock"
        assert api.active_runs == 1
        assert api.max_concurrent_runs == 1
    finally:
        release.set()
        for t in (first, *others):
            t.join(5)
        engine.close()

    assert all(not t.is_alive() for t in (first, *others))
    assert not errors
    assert len(api.run_calls) == 3
    assert lock.contentions >= 1
    assert api.max_concurrent_runs == 1


def test_speech_models_cohere_download_select_fallback_and_remove(remote, tmp_path, monkeypatch):
    remote.manifest["models"][0].update(id=cohere_model.MODEL_ID, source_sha256=cohere_model.REVISION)
    remote.manifest["models"][0]["files"][0]["path"] = cohere_model.GGUF_FILENAME
    monkeypatch.setattr(
        cohere_model,
        "FILES",
        {
            cohere_model.GGUF_FILENAME: (
                len(remote.data),
                hashlib.sha256(remote.data).hexdigest(),
                len(remote.compressed),
            )
        },
    )
    monkeypatch.setitem(
        cohere_model.PIN["files"][cohere_model.GGUF_FILENAME],
        "artifactSHA256",
        hashlib.sha256(remote.compressed).hexdigest(),
    )
    store = ModelStore(
        tmp_path / "models", origin=remote.origin, fixture=True, user_agent="CassiniTalk/test (GNOME; Linux; source)"
    )
    persisted = []
    models = SpeechModels(
        "whistle",
        persisted.append,
        lambda: None,
        store=store,
        cohere_available=lambda: True,
    )
    try:
        idle(models)
        snap = models.snapshot()
        assert snap["cohere"]["available"] is True
        assert snap["cohere"]["downloaded"] is False
        assert not models.select(cohere_model.MODEL_ID)

        # The automatic choice changes only after a successful, explicit download.
        assert models.download(cohere_model.MODEL_ID)
        idle(models)
        snap = models.snapshot()
        assert snap["cohere"]["downloaded"] is True
        assert snap["cohere"]["error"] is False
        assert snap["selected"] == cohere_model.MODEL_ID
        assert snap["cohere"]["notice"] == "models.cohereNano.nowDefault"

        # An explicit choice still takes precedence.
        assert models.select("whistle")
        assert models.select(cohere_model.MODEL_ID)
        assert persisted[-1] == cohere_model.MODEL_ID
        assert models.snapshot()["selected"] == cohere_model.MODEL_ID
        assert models.snapshot()["cohere"]["notice"] == "models.cohereNano.nowDefault"

        # A truncated GGUF triggers invalidFallback before the worker starts.
        gguf = store.root / cohere_model.MODEL_ID / cohere_model.REVISION / cohere_model.GGUF_FILENAME
        gguf.write_bytes(remote.data[:-1])
        models.cohere_client_factory = lambda *_a, **_k: pytest.fail("Corrupt GGUF reached native worker")
        assert models.start_cohere(Path("unused"), register=lambda _: pytest.fail("Registered corrupt worker")) is None
        assert models.snapshot()["selected"] == "whistle"
        assert models.snapshot()["cohere"]["notice"] == "models.cohereNano.invalidFallback"
        assert not (store.root / cohere_model.MODEL_ID / cohere_model.REVISION).exists()

        # A verified re-download restores the saved explicit choice.
        assert models.download(cohere_model.MODEL_ID)
        idle(models)
        assert models.choice_for_job() == cohere_model.MODEL_ID
        assert models.remove(cohere_model.MODEL_ID)
        idle(models)
        assert models.snapshot()["selected"] == "whistle"
        assert models.snapshot()["cohere"]["downloaded"] is False
        assert models.snapshot()["cohere"]["notice"] == "models.cohereNano.removedFallback"
    finally:
        models.close()
        if models._thread is not None:
            models._thread.join(2)


def test_speech_models_cohere_local_override(tmp_path, monkeypatch):
    payload = b"local-cohere-gguf"
    sha = hashlib.sha256(payload).hexdigest()
    local_gguf = tmp_path / cohere_model.GGUF_FILENAME
    local_gguf.write_bytes(payload)
    monkeypatch.setattr(cohere_model, "FILES", {cohere_model.GGUF_FILENAME: (len(payload), sha, len(payload))})
    monkeypatch.setenv("ZIRMETO_COHERE_MODEL", str(local_gguf))

    store = ModelStore(tmp_path / "models", user_agent="CassiniTalk/test")
    started = []

    class FakeClient:
        def __init__(self, bundle, model, runtime, *, timeout=120):
            started.append((Path(model), Path(runtime), timeout))

        def start(self):
            pass

    models = SpeechModels(
        cohere_model.MODEL_ID,
        lambda _v: None,
        lambda: None,
        store=store,
        cohere_available=lambda: True,
        cohere_client_factory=FakeClient,
    )
    try:
        idle(models)
        snap = models.snapshot()
        assert snap["selected"] == cohere_model.MODEL_ID
        assert snap["cohere"]["downloaded"] is True
        assert snap["cohere"]["local_override"] is True
        # Removing a local override is refused so external files are never deleted.
        assert models.remove(cohere_model.MODEL_ID) is False
        assert local_gguf.is_file()

        client = models.start_cohere(tmp_path / "bundle", register=lambda _c: None)
        assert client is not None
        assert started[0][0] == local_gguf
    finally:
        models.close()
        if models._thread is not None:
            models._thread.join(2)


def test_recognition_cache_and_strings_and_details(tmp_path):
    ident = recognition_cache_model(cohere_model.MODEL_ID, Path("unused"))
    assert ident is not None and ident.startswith(cohere_model.MODEL_TAG + "+transcribe@")
    assert recognition_cache.is_valid_model_identity(ident)

    expected_ids = (
        "models.cohereNano.name",
        "models.cohereNano.description",
        "models.cohereNano.description.short",
        "models.cohereNano.tradeoffNote",
        "models.cohereNano.removedFallback",
        "models.cohereNano.invalidFallback",
        "models.cohereNano.nowDefault",
        "details.model.cohereNano",
    )
    for lang in LANGUAGES:
        with using_language(lang):
            for sid in expected_ids:
                assert text(sid).strip(), (lang, sid)
            assert text("details.model.cohereNano") == "Cohere Transcribe 2 Nano"
            assert "Parakeet Ultra" in text("models.cohereNano.tradeoffNote")

    # Verify capture_details maps the cohere model tag to details.model.cohereNano.
    from zirmeto import capture_details

    meeting = SimpleNamespace(
        title="Test",
        directory=tmp_path,
        metadata={"transcript": {"model": cohere_model.MODEL_TAG}},
        tracks=(),
        speakers=(),
        transcript="done",
        audio_file=None,
        published_file=None,
        origin="own",
        duration_ms=1000,
        started_at=None,
        lifecycle="saved",
        capture_state="completed",
        capture_source="gnome",
    )
    report = capture_details.read_details(meeting)
    assert dict(report.writing)[text("details.writing.model")] == "Cohere Transcribe 2 Nano"


def test_cohere_only_installation_gates_parakeet_controls_selection_and_promotion(remote, tmp_path, monkeypatch):
    from zirmeto import parakeet_model, parakeet_suggestion

    remote.manifest["models"][0].update(id=cohere_model.MODEL_ID, source_sha256=cohere_model.REVISION)
    remote.manifest["models"][0]["files"][0]["path"] = cohere_model.GGUF_FILENAME
    monkeypatch.setattr(
        cohere_model,
        "FILES",
        {
            cohere_model.GGUF_FILENAME: (
                len(remote.data),
                hashlib.sha256(remote.data).hexdigest(),
                len(remote.compressed),
            )
        },
    )
    monkeypatch.setitem(
        cohere_model.PIN["files"][cohere_model.GGUF_FILENAME],
        "artifactSHA256",
        hashlib.sha256(remote.compressed).hexdigest(),
    )
    store = ModelStore(
        tmp_path / "models", origin=remote.origin, fixture=True, user_agent="CassiniTalk/test (GNOME; Linux; source)"
    )
    persisted = []
    models = SpeechModels(
        parakeet_model.MODEL_ID,
        persisted.append,
        lambda: None,
        store=store,
        parakeet_available=lambda: False,
        cohere_available=lambda: True,
        capable=lambda: True,
    )
    try:
        idle(models)
        snap = models.snapshot()
        assert snap["available"] is False
        assert snap["cohere"]["available"] is True
        assert snap["selected"] == "whistle"
        assert snap["downloaded"] is False
        assert snap.get("suggestible") is False
        assert parakeet_suggestion.offer(snap, False) is False
        assert models.choice_for_job() == "whistle"

        # Parakeet download, selection, removal, and job startup are all refused without Sherpa.
        assert models.download() is False
        assert models.select(parakeet_model.MODEL_ID) is False
        assert models.remove() is False
        assert models.start_parakeet(tmp_path / "bundle", register=lambda _c: None) is None

        # A verified Cohere install is the automatic choice even without Sherpa.
        assert models.download(cohere_model.MODEL_ID) is True
        idle(models)
        assert models.snapshot()["cohere"]["downloaded"] is True
        assert models.snapshot()["selected"] == cohere_model.MODEL_ID
        assert models.select(cohere_model.MODEL_ID) is True
        assert models.choice_for_job() == cohere_model.MODEL_ID
    finally:
        models.close()
        if models._thread is not None:
            models._thread.join(2)


def test_cohere_cache_hashes_versioned_runtime(tmp_path):
    from zirmeto.transcribe_runtime import runtime_identity

    binary = tmp_path / "libtranscribe.so.0.6.0"
    (tmp_path / "libtranscribe.so").symlink_to(binary.name)
    for content in (b"original", b"patched"):
        binary.write_bytes(content)
        assert runtime_identity(tmp_path) == hashlib.sha256(content).hexdigest()


def test_cohere_cache_includes_cpu_modules_and_ignores_duplicate_symlinks(tmp_path):
    from zirmeto.transcribe_runtime import runtime_identity

    (tmp_path / "libtranscribe.so").write_bytes(b"engine")
    (tmp_path / "libggml-cpu-x64.so").write_bytes(b"portable")
    cpu = tmp_path / "libggml-cpu-haswell.so"
    cpu.write_bytes(b"first")
    first = runtime_identity(tmp_path)
    (tmp_path / "libggml-cpu.so").symlink_to(cpu.name)
    assert runtime_identity(tmp_path) == first
    cpu.write_bytes(b"second")
    assert runtime_identity(tmp_path) != first


def test_worker_prepares_silero_during_verified_model_load(tmp_path):
    from zirmeto.whistle_worker import loading_recognizer

    detector_started = threading.Event()
    model_checked = threading.Event()
    model, detector = object(), object()

    def prepare(_bundle):
        detector_started.set()
        assert model_checked.wait(5)
        return tmp_path, detector

    def verified_open(path, runtime):
        assert (path, runtime) == (tmp_path / "weights", tmp_path / "runtime")
        assert detector_started.wait(5)
        model_checked.set()
        return model

    with loading_recognizer(verified_open, tmp_path / "weights", tmp_path / "runtime") as pending:
        assert prepare(tmp_path) == (tmp_path, detector)
        assert pending.result() is model


def test_worker_closes_model_when_detector_load_fails(tmp_path):
    from zirmeto.whistle_worker import loading_recognizer

    closed = threading.Event()

    def load(*_args):
        return SimpleNamespace(close=closed.set)

    with pytest.raises(ValueError, match="Detector failed"), loading_recognizer(load, tmp_path, tmp_path):
        raise ValueError("Detector failed")
    assert closed.is_set()


def test_cohere_worker_uses_private_backends(tmp_path, monkeypatch):
    from zirmeto import whistle_client
    from zirmeto.cohere_client import CohereClient

    monkeypatch.setattr(whistle_client, "verify_bundle", Path)
    monkeypatch.setenv("GGML_BACKEND_PATH", "/unrelated/module.so")
    monkeypatch.setenv("LD_PRELOAD", "/unrelated/shim.so")
    env = CohereClient(tmp_path, tmp_path, tmp_path).worker_environment()
    assert "GGML_BACKEND_PATH" not in env
    assert "LD_PRELOAD" not in env
    assert env["LD_LIBRARY_PATH"].split(":")[0] == str(tmp_path)


@pytest.mark.parametrize("coarse", [False, True])
def test_auto_mixed_script_alignment_and_reader(tmp_path, monkeypatch, coarse):
    np = pytest.importorskip("numpy")
    from zirmeto.meeting_text import find_transcript_matches, reading_markup, reading_target, reading_turns
    from zirmeto.portable import Word
    from zirmeto.speech_pipeline import recognise_segment
    from zirmeto.transcript import join_items, row_text

    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "1")
    phrase = "北京，您好！"
    units = (
        [(250, 1300, phrase)]
        if coarse
        else [(250, 420, "北"), (420, 680, "京，"), (720, 880, "您"), (880, 1300, "好！")]
    )
    records = [(10, 200, "Hello"), *units, (1350, 1700, "again.")]
    expected = f"Hello {phrase} again."
    api = FakeTranscribeAPI(
        words=[(a, b, text.encode()) for a, b, text in records], full_text=expected.encode(), detected_lang=None
    )
    engine = cohere.CohereTranscribe(tmp_path / "fake.gguf", verify=False, api=api)
    try:
        _, placed, _, _ = recognise_segment(
            engine, None, dict(startSample=16000, endSample=48000), samples=np.zeros(32000, dtype=np.float32)
        )
    finally:
        engine.close()
    assert api.run_calls[0][2] is None
    words = [Word("speaker", w["startMs"], w["endMs"], w["text"]) for w in placed]
    assert words == [Word("speaker", a + 1000, b + 1000, text) for a, b, text in records]
    rows = reading_turns(words)
    row = rows[0]
    assert row_text(row)[0] == row.text == expected
    assert join_items(row, lambda owner, i: owner.items[i], lambda _: None)[1][2] == len(
        ("Hello " + units[0][2]).encode()
    ) + int(coarse)
    assert find_transcript_matches(rows, "您好")[0].start_ms == (1250 if coarse else 1720)
    for index, word in enumerate(words):
        uri = f"item:{index}"
        target, source = reading_target(row, uri)
        assert (target.start_ms, target.speaker, source) == (word.start_ms, word.speaker, index)
        active = rows.playback.at(word.start_ms)
        assert active == index
        markup = reading_markup(row, word.start_ms, str, active_index=active)
        assert markup.count("background=") == 1
        assert f'<a href="{uri}"><span background=' in markup


@pytest.mark.parametrize(
    ("units", "expected", "needle"),
    [
        (["读", "《红", "楼", "梦》"], "读《红楼梦》", "《红楼梦"),
        (["你", "好", "(北", "京)"], "你好(北京)", "(北京"),
        (["他", "说", '"你', '好"'], "他说“你好”", "“你好"),
        (["人", "々", "は"], "人々は", "々は"),
        (["ｶ", "ﾀ", "ｶ", "ﾅ"], "ｶﾀｶﾅ", "ﾀｶ"),
        (["カ", "ㇰ", "〇", "〆"], "カㇰ〇〆", "ㇰ〇"),
        (["北", "京，", "您", "好！"], "北京，您好！", "您好"),
    ],
)
def test_auto_cjk_reader_find_and_subtitles(units, expected, needle):
    from zirmeto.export_model import srt, webvtt
    from zirmeto.meeting_text import find_transcript_matches, reading_turns
    from zirmeto.portable import Word
    from zirmeto.transcript import normalize_quote_items, row_text

    items = normalize_quote_items(
        [dict(speaker="s", startMs=i * 100, endMs=i * 100 + 90, text=t) for i, t in enumerate(units)]
    )
    rows = reading_turns([Word("s", w["startMs"], w["endMs"], w["text"], text_is_stored=True) for w in items])
    assert row_text(rows[0])[0] == rows[0].text == expected
    assert find_transcript_matches(rows, needle)[0].start_ms == next(
        w["startMs"] for w in items if w["text"].startswith(needle[0])
    )
    value = dict(items=items, speakers=[dict(id="s", name="A")], verbatim=True)
    assert expected in srt(value)
    assert expected in webvtt(value)


def test_patched_cohere_profile(tmp_path, monkeypatch):
    pytest.importorskip("numpy")

    from zirmeto.speech_pipeline import process_tracks

    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "1")
    model = cohere.CohereTranscribe(tmp_path / "fake.gguf", verify=False, api=FakeTranscribeAPI())
    try:
        result = process_tracks(
            model, [], None, lambda *a, **kw: None, detector=SimpleNamespace(runtime={}), cohere_final=True
        )
        assert result["cohereFinal"]["profile"] == "cohere-vad-final-v1-cjk1"
    finally:
        model.close()
