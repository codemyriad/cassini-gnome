# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1287/D-1288 Cohere Transcribe 2 Nano Q4_K_M adapter via transcribe.cpp C API.

Import only in the isolated speech child process, never in GTK.
"""

import ctypes as C
import logging
import os
import threading
from pathlib import Path

from .cohere_abi import (
    ABI_STRUCTS,
    PARTIAL_RESULT_STATUSES,
    TRANSCRIBE_BACKEND_CPU,
    TRANSCRIBE_OK,
    TRANSCRIBE_TIMESTAMPS_NONE,
    TRANSCRIBE_TIMESTAMPS_WORD,
    TRANSCRIBE_TRANSCRIPT_STYLE_CLEAN,
    TRANSCRIBE_TRANSCRIPT_STYLE_VERBATIM,
    TranscribeModelLoadParams,
    TranscribeRunParams,
    TranscribeSessionParams,
    TranscribeWord,
)
from .cohere_model import SUPPORTED_LANGUAGES, resolve_gguf_path, verify_model
from .speech_threads import cohere_threads
from .transcribe_runtime import library_path

LOG = logging.getLogger(__name__)


def normalize_language(language):
    """Map a BCP-47 language hint to a Cohere-supported ISO code, or None for autodetect."""
    if not isinstance(language, str):
        return None
    cleaned = language.strip().lower().replace("_", "-")
    if not cleaned or cleaned in ("auto", "und"):
        return None
    primary = cleaned.split("-", 1)[0]
    return primary if primary in SUPPORTED_LANGUAGES else None


def _configure_api(api):
    signatures = {
        "transcribe_version": ([], C.c_char_p),
        "transcribe_version_commit": ([], C.c_char_p),
        "transcribe_status_string": ([C.c_int], C.c_char_p),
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


def _status_text(api, status):
    raw = api.transcribe_status_string(int(status))
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw) if raw is not None else f"status {status}"


class CohereTranscribe:
    """Cohere Transcribe 2 Nano Q4_K_M recognizer backed by libtranscribe.so (transcribe.cpp 0.6.0)."""

    initial_realtime_factor = 0.1
    transcript_style = "clean"

    def __init__(self, model, runtime=None, *, verify=True, n_threads=None, api=None):
        if os.environ.get("ORT_DISABLE_TELEMETRY") != "1":
            raise RuntimeError("ORT_DISABLE_TELEMETRY must be 1 before loading Cohere Transcribe")
        gguf = resolve_gguf_path(model)
        if verify:
            verify_model(gguf)
        if api is None:
            lib_file = library_path(runtime)
            if not lib_file.is_file():
                raise RuntimeError(f"Cohere Transcribe runtime not found: {lib_file}")
            # RTLD_LOCAL avoids symbol clashes with ONNX Runtime / Whistle in the same process.
            self.api = C.CDLL(str(lib_file), mode=C.RTLD_LOCAL)
            _configure_api(self.api)
            _check_abi_sizes(self.api)
        else:
            self.api = api
        raw_version = self.api.transcribe_version()
        self.auto_cjk = self.api.transcribe_version_commit().endswith(b"+zirmeto-cjk1")
        self.version = (
            raw_version.decode("utf-8", errors="replace")
            if isinstance(raw_version, bytes)
            else str(raw_version or "0.6.0")
        )
        # D-1287: ggml spin-wait barriers regress ~4.5x when oversubscribing physical cores.
        self.n_threads = max(1, min(4, int(n_threads))) if n_threads is not None else cohere_threads()
        self._run_lock = threading.Lock()
        self._model = C.c_void_p()
        self._session = C.c_void_p()

        load_params = TranscribeModelLoadParams()
        self.api.transcribe_model_load_params_init(C.byref(load_params))
        load_params.backend = TRANSCRIBE_BACKEND_CPU
        load_params.no_mmap = False
        encoded_path = os.fsencode(Path(gguf).resolve(strict=verify))
        st = int(self.api.transcribe_model_load_file(encoded_path, C.byref(load_params), C.byref(self._model)))
        if st != TRANSCRIBE_OK or not self._model.value:
            self._model = C.c_void_p()
            raise RuntimeError(f"Could not load Cohere Transcribe model: {_status_text(self.api, st)}")

        session_params = TranscribeSessionParams()
        self.api.transcribe_session_params_init(C.byref(session_params))
        session_params.n_threads = self.n_threads
        st = int(self.api.transcribe_session_init(self._model, C.byref(session_params), C.byref(self._session)))
        if st != TRANSCRIBE_OK or not self._session.value:
            self.api.transcribe_model_free(self._model)
            self._model = C.c_void_p()
            self._session = C.c_void_p()
            raise RuntimeError(f"Could not initialize Cohere Transcribe session: {_status_text(self.api, st)}")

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
            run_params = TranscribeRunParams()
            self.api.transcribe_run_params_init(C.byref(run_params))
            run_params.timestamps = TRANSCRIBE_TIMESTAMPS_WORD if word_timestamps else TRANSCRIBE_TIMESTAMPS_NONE
            run_params.language = lang_bytes
            run_params.transcript_style = {
                "clean": TRANSCRIBE_TRANSCRIPT_STYLE_CLEAN,
                "verbatim": TRANSCRIBE_TRANSCRIPT_STYLE_VERBATIM,
            }[self.transcript_style]

            st = int(
                self.api.transcribe_run(
                    self._session,
                    values.ctypes.data_as(C.POINTER(C.c_float)),
                    len(values),
                    C.byref(run_params),
                )
            )
            if st in PARTIAL_RESULT_STATUSES:
                LOG.warning("Cohere Transcribe returned partial transcript (%s)", _status_text(self.api, st))
            elif st != TRANSCRIBE_OK:
                raise RuntimeError(f"Cohere Transcribe failed: {_status_text(self.api, st)}")

            raw_text = self.api.transcribe_full_text(self._session)
            full_text = raw_text.decode("utf-8", errors="replace").strip() if raw_text else ""

            detected = None
            detect_fn = getattr(self.api, "transcribe_detected_language", None)
            if detect_fn is not None:
                raw_lang = detect_fn(self._session)
                if raw_lang:
                    detected = raw_lang.decode("utf-8", errors="replace").strip() or None
            resolved_language = detected or lang_code or "und"

            words = []
            if word_timestamps:
                n_words = int(self.api.transcribe_n_words(self._session))
                if not 0 <= n_words <= 1_000_000:
                    raise ValueError(f"Cohere Transcribe returned invalid word count: {n_words}")
                for index in range(n_words):
                    word_row = TranscribeWord()
                    self.api.transcribe_word_init(C.byref(word_row))
                    wst = int(self.api.transcribe_get_word(self._session, index, C.byref(word_row)))
                    if wst != TRANSCRIBE_OK:
                        raise RuntimeError(
                            f"Cohere Transcribe failed reading word {index}: {_status_text(self.api, wst)}"
                        )
                    if not word_row.text:
                        continue
                    # Copy session-owned C string immediately before next run.
                    token_text = word_row.text.decode("utf-8", errors="replace").strip()
                    if not token_text:
                        continue
                    start_ms = max(0, int(word_row.t0_ms))
                    end_ms = max(start_ms, int(word_row.t1_ms))
                    words.append(dict(start=start_ms / 1000.0, end=end_ms / 1000.0, word=token_text))

            return dict(text=full_text, language=resolved_language, words=words)

    def close(self):
        with self._run_lock:
            if self._session.value:
                self.api.transcribe_session_free(self._session)
                self._session = C.c_void_p()
            if self._model.value:
                self.api.transcribe_model_free(self._model)
                self._model = C.c_void_p()
