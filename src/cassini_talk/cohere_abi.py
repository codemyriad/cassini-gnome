# SPDX-License-Identifier: GPL-3.0-or-later
"""Pinned C ABI layout for handy-computer/transcribe.cpp 0.6.0 (fcdf11ce, include/transcribe.h)."""

import ctypes as C

# transcribe_status
TRANSCRIBE_OK = 0
TRANSCRIBE_ERR_INVALID_ARG = 1
TRANSCRIBE_ERR_NOT_IMPLEMENTED = 2
TRANSCRIBE_ERR_FILE_NOT_FOUND = 3
TRANSCRIBE_ERR_GGUF = 4
TRANSCRIBE_ERR_UNSUPPORTED_ARCH = 5
TRANSCRIBE_ERR_UNSUPPORTED_VARIANT = 6
TRANSCRIBE_ERR_OOM = 7
TRANSCRIBE_ERR_BACKEND = 8
TRANSCRIBE_ERR_SAMPLE_RATE = 9
TRANSCRIBE_ERR_UNSUPPORTED_LANGUAGE = 10
TRANSCRIBE_ERR_UNSUPPORTED_TASK = 11
TRANSCRIBE_ERR_UNSUPPORTED_TIMESTAMPS = 12
TRANSCRIBE_ERR_ABORTED = 13
TRANSCRIBE_ERR_BAD_STRUCT_SIZE = 14
TRANSCRIBE_ERR_UNSUPPORTED_PNC = 15
TRANSCRIBE_ERR_UNSUPPORTED_ITN = 16
TRANSCRIBE_ERR_INPUT_TOO_LONG = 17
TRANSCRIBE_ERR_OUTPUT_TRUNCATED = 18
TRANSCRIBE_ERR_OUTPUT_REPETITION = 19
TRANSCRIBE_ERR_UNSUPPORTED_ROLE = 20
TRANSCRIBE_ERR_INPUT_TOO_SHORT = 21

PARTIAL_RESULT_STATUSES = frozenset({TRANSCRIBE_ERR_OUTPUT_TRUNCATED, TRANSCRIBE_ERR_OUTPUT_REPETITION})

# transcribe_abi_struct
TRANSCRIBE_ABI_MODEL_LOAD_PARAMS = 0
TRANSCRIBE_ABI_SESSION_PARAMS = 1
TRANSCRIBE_ABI_RUN_PARAMS = 2
TRANSCRIBE_ABI_WORD = 7

# transcribe_backend_request
TRANSCRIBE_BACKEND_AUTO = 0
TRANSCRIBE_BACKEND_CPU = 1
TRANSCRIBE_BACKEND_METAL = 2
TRANSCRIBE_BACKEND_VULKAN = 3
TRANSCRIBE_BACKEND_CPU_ACCEL = 4
TRANSCRIBE_BACKEND_CUDA = 5
TRANSCRIBE_BACKEND_ROCM = 6

# transcribe_task
TRANSCRIBE_TASK_TRANSCRIBE = 0
TRANSCRIBE_TASK_TRANSLATE = 1
TRANSCRIBE_TASK_INSTRUCT = 2

# transcribe_timestamp_kind
TRANSCRIBE_TIMESTAMPS_NONE = 0
TRANSCRIBE_TIMESTAMPS_AUTO = 1
TRANSCRIBE_TIMESTAMPS_SEGMENT = 2
TRANSCRIBE_TIMESTAMPS_WORD = 3
TRANSCRIBE_TIMESTAMPS_TOKEN = 4

# transcribe_kv_type
TRANSCRIBE_KV_TYPE_AUTO = 0
TRANSCRIBE_KV_TYPE_F32 = 1
TRANSCRIBE_KV_TYPE_F16 = 2

# transcribe_pnc_mode / transcribe_itn_mode / transcribe_diarize_mode
TRANSCRIBE_PNC_MODE_DEFAULT = 0
TRANSCRIBE_ITN_MODE_DEFAULT = 0
TRANSCRIBE_DIARIZE_MODE_DEFAULT = 0

# transcribe_transcript_style
TRANSCRIBE_TRANSCRIPT_STYLE_DEFAULT = 0
TRANSCRIBE_TRANSCRIPT_STYLE_VERBATIM = 1
TRANSCRIBE_TRANSCRIPT_STYLE_CLEAN = 2


class TranscribeModelLoadParams(C.Structure):
    _fields_ = [
        ("struct_size", C.c_uint64),
        ("backend", C.c_int),
        ("device", C.c_void_p),
        ("no_mmap", C.c_bool),
        ("metadata_only", C.c_bool),
    ]


class TranscribeSessionParams(C.Structure):
    _fields_ = [
        ("struct_size", C.c_uint64),
        ("n_threads", C.c_int),
        ("kv_type", C.c_int),
        ("n_ctx", C.c_int32),
    ]


class TranscribeRunParams(C.Structure):
    _fields_ = [
        ("struct_size", C.c_uint64),
        ("task", C.c_int),
        ("timestamps", C.c_int),
        ("pnc", C.c_int),
        ("itn", C.c_int),
        ("diarize", C.c_int),
        ("language", C.c_char_p),
        ("target_language", C.c_char_p),
        ("keep_special_tags", C.c_bool),
        ("family", C.c_void_p),
        ("spec_k_drafts", C.c_int32),
        ("vocabulary", C.c_void_p),
        ("n_vocabulary", C.c_int32),
        ("prompt", C.c_char_p),
        ("prefix", C.c_char_p),
        ("transcript_style", C.c_int),
    ]


class TranscribeWord(C.Structure):
    _fields_ = [
        ("struct_size", C.c_uint64),
        ("t0_ms", C.c_int64),
        ("t1_ms", C.c_int64),
        ("seg_index", C.c_int),
        ("first_token", C.c_int),
        ("n_tokens", C.c_int),
        ("text", C.c_char_p),
    ]


ABI_STRUCTS = (
    (TRANSCRIBE_ABI_MODEL_LOAD_PARAMS, TranscribeModelLoadParams),
    (TRANSCRIBE_ABI_SESSION_PARAMS, TranscribeSessionParams),
    (TRANSCRIBE_ABI_RUN_PARAMS, TranscribeRunParams),
    (TRANSCRIBE_ABI_WORD, TranscribeWord),
)
