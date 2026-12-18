# SPDX-License-Identifier: GPL-3.0-or-later
"""Cohere Transcribe 2 Nano Q4_K_M via the shared Zirmeto inference library.

Import only in the isolated speech child process, never in GTK.
"""

import ctypes as C
import logging
import os
import threading
from pathlib import Path

from . import cohere_model
from .cohere_abi import (
    ABI_STRUCTS,
    INFERENCE_ABI_VERSION,
    PARTIAL_RESULT_STATUSES,
    TRANSCRIBE_BACKEND_CPU,
    TRANSCRIBE_OK,
    TRANSCRIBE_TIMESTAMPS_NONE,
    TRANSCRIBE_TIMESTAMPS_WORD,
    TRANSCRIBE_TRANSCRIPT_STYLE_CLEAN,
    TRANSCRIBE_TRANSCRIPT_STYLE_VERBATIM,
    InferenceWord,
    TranscribeModelLoadParams,
    TranscribeRunParams,
    TranscribeSessionParams,
    TranscribeWord,
    configure_inference,
)
from .model_download import verify_recognizer_model
from .speech_threads import cohere_threads
from .transcribe_runtime import is_inference_library, library_path

LOG = logging.getLogger(__name__)


def normalize_language(language):
    """Map a BCP-47 language hint to a Cohere-supported ISO code, or None for autodetect."""
    if not isinstance(language, str):
        return None
    cleaned = language.strip().lower().replace("_", "-")
    if not cleaned or cleaned in ("auto", "und"):
        return None
    primary = cleaned.split("-", 1)[0]
    return primary if primary in cohere_model.SUPPORTED_LANGUAGES else None


def _configure_api(api):
    signatures = {
        "transcribe_version": ([], C.c_char_p),
        "transcribe_version_commit": ([], C.c_char_p),
        "transcribe_status_string": ([C.c_int], C.c_char_p),
        "transcribe_init_backends_default": ([], C.c_int),
        "transcribe_abi_struct_size": ([C.c_int], C.c_size_t),
        "transcribe_model_load_params_init": ([C.POINTER(TranscribeModelLoadParams)], None),
        "transcribe_model_load_file": (
            [C.c_char_p, C.POINTER(TranscribeModelLoadParams), C.POINTER(C.c_void_p)],
            C.c_int,
        ),
        "transcribe_model_free": ([C.c_void_p], None),
        "transcribe_session_params_init": ([C.POINTER(TranscribeSessionParams)], None),
        "transcribe_session_init": (
            [C.c_void_p, C.POINTER(TranscribeSessionParams), C.POINTER(C.c_void_p)],
            C.c_int,
        ),
        "transcribe_session_free": ([C.c_void_p], None),
        "transcribe_run_params_init": ([C.POINTER(TranscribeRunParams)], None),
        "transcribe_run": (
            [C.c_void_p, C.POINTER(C.c_float), C.c_int, C.POINTER(TranscribeRunParams)],
            C.c_int,
        ),
        "transcribe_full_text": ([C.c_void_p], C.c_char_p),
        "transcribe_detected_language": ([C.c_void_p], C.c_char_p),
        "transcribe_n_words": ([C.c_void_p], C.c_int),
        "transcribe_word_init": ([C.POINTER(TranscribeWord)], None),
        "transcribe_get_word": ([C.c_void_p, C.c_int, C.POINTER(TranscribeWord)], C.c_int),
    }
    for name, (argtypes, restype) in signatures.items():
        fn = getattr(api, name, None)
        if fn is None:
            if name in ("transcribe_abi_struct_size", "transcribe_detected_language"):
                continue
            raise RuntimeError(f"libtranscribe.so is missing required symbol: {name}")
        fn.argtypes, fn.restype = argtypes, restype


def _check_abi_sizes(api):
    probe = getattr(api, "transcribe_abi_struct_size", None)
    if probe is None:
        return
    for struct_id, cls in ABI_STRUCTS:
        native_size = int(probe(struct_id))
        if native_size > 0 and native_size != C.sizeof(cls):
            raise RuntimeError(
                f"transcribe.cpp ABI mismatch for {cls.__name__}: Python={C.sizeof(cls)} B, native={native_size} B"
            )


def _status_text(native, status):
    raw = native.message(int(status))
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw) if raw is not None else f"status {status}"


class _Inference:
    """Only zirmeto-inference receives this library's opaque session handle."""

    def __init__(self, api):
        abi = api.zi_abi_version()
        if abi != INFERENCE_ABI_VERSION:
            raise RuntimeError(f"zirmeto-inference ABI mismatch: expected {INFERENCE_ABI_VERSION}, got {abi}")
        self.version = api.zi_backend_version()
        self.commit = api.zi_backend_commit()
        self.message = api.zi_message
        self.open = api.zi_open_cohere
        self.run = api.zi_run_ex
        self.full_text = api.zi_full_text
        self.detected_language = api.zi_detected_language
        self.word_count = api.zi_word_count
        self._get_word = api.zi_get_word
        self.close = api.zi_close

    def word(self, session, index):
        row = InferenceWord()
        st = self._get_word(session, index, C.byref(row))
        if st != TRANSCRIBE_OK:
            raise RuntimeError(f"Cohere Transcribe failed reading word {index}: {_status_text(self, st)}")
        return row.text, row.start_ms, row.end_ms


class _LegacyTranscribe:
    """An explicitly selected standalone transcribe.cpp or a pre-inference bundle."""

    def __init__(self, api):
        self.api = api
        self.version = api.transcribe_version()
        self.commit = api.transcribe_version_commit()
        self.message = api.transcribe_status_string
        self.full_text = api.transcribe_full_text
        self.detected_language = getattr(api, "transcribe_detected_language", None)
        self.word_count = api.transcribe_n_words

    def open(self, path, threads, out):
        self._model = C.c_void_p()
        load = TranscribeModelLoadParams()
        self.api.transcribe_model_load_params_init(C.byref(load))
        load.backend = TRANSCRIBE_BACKEND_CPU
        load.no_mmap = False
        st = int(self.api.transcribe_model_load_file(path, C.byref(load), C.byref(self._model)))
        if st != TRANSCRIBE_OK or not self._model.value:
            raise RuntimeError(f"Could not load Cohere Transcribe model: {_status_text(self, st)}")
        params = TranscribeSessionParams()
        self.api.transcribe_session_params_init(C.byref(params))
        params.n_threads = threads
        return self.api.transcribe_session_init(self._model, C.byref(params), out)

    def run(self, session, pcm, samples, language, verbatim, timestamps):
        params = TranscribeRunParams()
        self.api.transcribe_run_params_init(C.byref(params))
        params.timestamps = TRANSCRIBE_TIMESTAMPS_WORD if timestamps else TRANSCRIBE_TIMESTAMPS_NONE
        params.language = language
        params.transcript_style = (
            TRANSCRIBE_TRANSCRIPT_STYLE_VERBATIM if verbatim else TRANSCRIBE_TRANSCRIPT_STYLE_CLEAN
        )
        return self.api.transcribe_run(session, pcm, samples, C.byref(params))

    def word(self, session, index):
        row = TranscribeWord()
        self.api.transcribe_word_init(C.byref(row))
        st = self.api.transcribe_get_word(session, index, C.byref(row))
        if st != TRANSCRIBE_OK:
            raise RuntimeError(f"Cohere Transcribe failed reading word {index}: {_status_text(self, st)}")
        return row.text, row.t0_ms, row.t1_ms

    def close(self, session):
        if session.value:
            self.api.transcribe_session_free(session)
        self.api.transcribe_model_free(self._model)


def _load_native(runtime):
    lib_file = library_path(runtime)
    if not lib_file.is_file():
        raise RuntimeError(f"Cohere Transcribe runtime not found: {lib_file}")
    # RTLD_LOCAL avoids symbol clashes with ONNX Runtime / Whistle in the same process.
    api = C.CDLL(str(lib_file.absolute()), mode=C.RTLD_LOCAL)
    if is_inference_library(lib_file):
        configure_inference(api)
        return _Inference(api)
    _configure_api(api)
    _check_abi_sizes(api)
    native = _LegacyTranscribe(api)
    status = api.transcribe_init_backends_default()
    if status != TRANSCRIBE_OK:
        raise RuntimeError(f"Could not initialize Cohere CPU backend: {_status_text(native, status)}")
    return native


class CohereTranscribe:
    """One reusable recognizer owned by the speech worker."""

    initial_realtime_factor = 0.1
    transcript_style = "clean"

    def __init__(self, model, runtime=None, *, verify=True, n_threads=None, api=None):
        if os.environ.get("ORT_DISABLE_TELEMETRY") != "1":
            raise RuntimeError("ORT_DISABLE_TELEMETRY must be 1 before loading Cohere Transcribe")
        gguf = cohere_model.resolve_gguf_path(model)
        if verify:
            verify_recognizer_model(cohere_model, model)
        self._native = _load_native(runtime) if api is None else _LegacyTranscribe(api)
        if isinstance(self._native, _LegacyTranscribe):
            self.api = self._native.api
        raw_version = self._native.version
        self.auto_cjk = (self._native.commit or b"").endswith(b"+zirmeto-cjk1")
        self.version = (
            raw_version.decode("utf-8", errors="replace")
            if isinstance(raw_version, bytes)
            else str(raw_version or "0.6.0")
        )
        # A caller can request a smaller pool. Keep the topology and quota
        # limits even for explicit requests (ggml uses spin-wait barriers).
        self.n_threads = cohere_threads()
        if n_threads is not None:
            self.n_threads = max(1, min(self.n_threads, int(n_threads)))
        self._run_lock = threading.Lock()
        self._session = C.c_void_p()
        encoded_path = os.fsencode(Path(gguf).resolve(strict=verify))
        st = int(self._native.open(encoded_path, self.n_threads, C.byref(self._session)))
        if st != TRANSCRIBE_OK or not self._session.value:
            self._native.close(self._session)
            raise RuntimeError(f"Could not initialize Cohere Transcribe session: {_status_text(self._native, st)}")

    def transcribe(self, samples, *, language=None, word_timestamps=True):
        import numpy as np

        if not self._session.value:
            raise RuntimeError("Cohere Transcribe session is closed")
        values = np.ascontiguousarray(samples, dtype=np.float32)
        if values.ndim != 1 or not 0 < len(values) < 2**31 or not np.isfinite(values).all():
            raise ValueError("Expected finite mono float32 audio")
        lang_code = normalize_language(language)
        lang_bytes = lang_code.encode("ascii") if lang_code is not None else None

        # D-1287 / transcribe.h 0.x: at most one transcribe_run per transcribe_model at a time.
        with self._run_lock:
            if not self._session.value:
                raise RuntimeError("Cohere Transcribe session is closed")
            verbatim = {"clean": False, "verbatim": True}[self.transcript_style]
            native = self._native
            st = int(
                native.run(
                    self._session,
                    values.ctypes.data_as(C.POINTER(C.c_float)),
                    len(values),
                    lang_bytes,
                    verbatim,
                    bool(word_timestamps),
                )
            )
            if st in PARTIAL_RESULT_STATUSES:
                LOG.warning("Cohere Transcribe returned partial transcript (%s)", _status_text(native, st))
            elif st != TRANSCRIBE_OK:
                raise RuntimeError(f"Cohere Transcribe failed: {_status_text(native, st)}")

            raw_text = native.full_text(self._session)
            full_text = raw_text.decode("utf-8", errors="replace").strip() if raw_text else ""

            detected = None
            detect_fn = native.detected_language
            if detect_fn is not None:
                raw_lang = detect_fn(self._session)
                if raw_lang:
                    detected = raw_lang.decode("utf-8", errors="replace").strip() or None
            resolved_language = detected or lang_code or "und"

            words = []
            if word_timestamps:
                n_words = int(native.word_count(self._session))
                if not 0 <= n_words <= 1_000_000:
                    raise ValueError(f"Cohere Transcribe returned invalid word count: {n_words}")
                for index in range(n_words):
                    text, start_ms, end_ms = native.word(self._session, index)
                    if not text:
                        continue
                    # Copy session-owned C string immediately before next run.
                    token_text = text.decode("utf-8", errors="replace").strip()
                    if not token_text:
                        continue
                    start_ms = max(0, start_ms)
                    end_ms = max(start_ms, end_ms)
                    words.append(dict(start=start_ms / 1000.0, end=end_ms / 1000.0, word=token_text))

            return dict(text=full_text, language=resolved_language, words=words)

    def close(self):
        with self._run_lock:
            if self._session.value:
                self._native.close(self._session)
                self._session = C.c_void_p()
