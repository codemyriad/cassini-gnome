# SPDX-License-Identifier: GPL-3.0-or-later
"""Contract between the isolated GNOME worker and zirmeto-inference."""

import ctypes as C
import hashlib
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from zirmeto import cohere, cohere_abi, transcribe_runtime


@pytest.fixture
def shared(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "1")
    monkeypatch.setattr(cohere, "cohere_threads", lambda: 4)
    (tmp_path / "libtranscribe.so").write_bytes(b"backend")
    entry = tmp_path / "libzirmeto_inference.so"
    entry.write_bytes(b"shared")

    def open_session(path, threads, out):
        assert path == os.fsencode(tmp_path / "model.gguf")
        assert threads == 4
        out._obj.value = 123
        return 0

    def get_word(session, index, out):
        assert session.value == 123
        word = out._obj
        assert isinstance(word, cohere_abi.InferenceWord)
        word.text, word.start_ms, word.end_ms = [
            ("  世界 ".encode(), -1, 200),
            (b" ", 200, 201),
            (b"!", 211, 210),
        ][index]
        return 0

    api = SimpleNamespace(
        zi_abi_version=Mock(return_value=1),
        zi_backend_version=Mock(return_value=b"0.6.0"),
        zi_backend_commit=Mock(return_value=b"fcdf11ce+zirmeto-cjk1"),
        zi_message=Mock(side_effect=lambda code: f"error-{code}".encode()),
        zi_open_cohere=Mock(side_effect=open_session),
        zi_close=Mock(),
        zi_run_ex=Mock(return_value=0),
        zi_full_text=Mock(return_value=" 世界! ".encode()),
        zi_detected_language=Mock(return_value=b"zh"),
        zi_word_count=Mock(return_value=3),
        zi_get_word=Mock(side_effect=get_word),
    )

    def load(path, mode):
        assert path == str(entry)
        assert mode == C.RTLD_LOCAL
        return api

    monkeypatch.setattr(cohere.C, "CDLL", load)
    return api


def test_shared_inference_session_reuses_pcm_and_respects_style_and_timestamps(tmp_path, shared):
    import numpy as np

    pcm = np.zeros(16000, dtype=np.float32)
    engine = cohere.CohereTranscribe(tmp_path / "model.gguf", tmp_path, verify=False, n_threads=12)
    try:
        assert engine.auto_cjk and engine.version == "0.6.0"
        assert shared.zi_open_cohere.argtypes[-1] == C.POINTER(C.c_void_p)
        assert shared.zi_get_word.argtypes[-1] == C.POINTER(cohere_abi.InferenceWord)
        for status in (0, 18, 19):
            shared.zi_run_ex.return_value = status
            assert engine.transcribe(pcm, language="fi-FI") == {
                "text": "世界!",
                "language": "zh",
                "words": [
                    {"word": "世界", "start": 0.0, "end": 0.2},
                    {"word": "!", "start": 0.211, "end": 0.211},
                ],
            }
        handle, pointer, *options = shared.zi_run_ex.call_args.args
        assert handle.value == 123
        assert C.addressof(pointer.contents) == pcm.ctypes.data
        assert options == [16000, None, False, True]

        engine.transcript_style = "verbatim"
        shared.zi_run_ex.return_value = 0
        shared.zi_detected_language.return_value = None
        assert engine.transcribe(pcm, language="zh-Hans", word_timestamps=False)["words"] == []
        assert shared.zi_run_ex.call_args.args[2:] == (16000, b"zh", True, False)
        assert shared.zi_word_count.call_count == 3
        shared.zi_open_cohere.assert_called_once()
    finally:
        engine.close()
        engine.close()
    shared.zi_close.assert_called_once()
    with pytest.raises(RuntimeError, match="closed"):
        engine.transcribe(pcm)


def test_shared_errors_do_not_read_previous_results(tmp_path, shared):
    import numpy as np

    engine = cohere.CohereTranscribe(tmp_path / "model.gguf", tmp_path, verify=False)
    try:
        pcm = np.zeros(16000, dtype=np.float32)
        shared.zi_run_ex.return_value = 13
        with pytest.raises(RuntimeError, match="error-13"):
            engine.transcribe(pcm)
        shared.zi_full_text.assert_not_called()
        shared.zi_word_count.assert_not_called()
        shared.zi_run_ex.return_value = 0
        shared.zi_get_word.side_effect = lambda *_args: 7
        with pytest.raises(RuntimeError, match="reading word 0: error-7"):
            engine.transcribe(pcm)
    finally:
        engine.close()


def test_shared_abi_incompatibility_is_not_silently_ignored(tmp_path, shared):
    shared.zi_abi_version.return_value = 2
    with pytest.raises(RuntimeError, match="zirmeto-inference ABI mismatch"):
        cohere.CohereTranscribe(tmp_path / "model.gguf", tmp_path, verify=False)
    shared.zi_open_cohere.assert_not_called()
    del shared.zi_run_ex
    with pytest.raises(RuntimeError, match="missing required symbol: zi_run_ex"):
        cohere.CohereTranscribe(tmp_path / "model.gguf", tmp_path, verify=False)


def test_runtime_cache_covers_shim_backend_and_cpu_plugin(tmp_path, monkeypatch):
    backend = tmp_path / "libtranscribe.so"
    (tmp_path / "libggml-old.so").symlink_to("missing.so")
    backend.write_bytes(b"backend")
    monkeypatch.delenv("ZIRMETO_TRANSCRIBE_LIB", raising=False)
    monkeypatch.setenv("ZIRMETO_TRANSCRIBE_BUNDLE", str(tmp_path))
    assert transcribe_runtime.library_path() == backend
    initial = transcribe_runtime.runtime_identity()
    assert initial == hashlib.sha256(b"backend").hexdigest()

    entry = tmp_path / "libzirmeto_inference.so"
    entry.write_bytes(b"shared")
    assert transcribe_runtime.library_path() == entry
    assert transcribe_runtime.available()
    first = transcribe_runtime.runtime_identity()
    entry.write_bytes(b"updated")
    second = transcribe_runtime.runtime_identity()
    backend.write_bytes(b"changed")
    third = transcribe_runtime.runtime_identity()
    (tmp_path / "libggml-cpu-x64.so").write_bytes(b"cpu")
    fourth = transcribe_runtime.runtime_identity()
    assert len({initial, first, second, third, fourth}) == 5

    monkeypatch.setenv("ZIRMETO_TRANSCRIBE_LIB", str(backend))
    assert transcribe_runtime.library_path() == backend
    assert transcribe_runtime.runtime_path() == backend
    assert transcribe_runtime.runtime_identity() != fourth
    assert transcribe_runtime.runtime_identity() == transcribe_runtime.runtime_identity(backend)
    backend.unlink()
    assert not transcribe_runtime.available(tmp_path)
