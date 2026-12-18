#include "inference.h"
#include <limits.h>
#include <stdbool.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <transcribe.h>

struct zi_session {
    struct transcribe_model *model;
    struct transcribe_session *decoder;
    atomic_bool cancelled;
    bool has_result;
    int words;
};

_Static_assert(ZI_OK == (int)TRANSCRIBE_OK && ZI_INVALID_ARGUMENT == (int)TRANSCRIBE_ERR_INVALID_ARG &&
               ZI_OUT_OF_MEMORY == (int)TRANSCRIBE_ERR_OOM &&
               ZI_ABORTED == (int)TRANSCRIBE_ERR_ABORTED &&
               ZI_OUTPUT_TRUNCATED == (int)TRANSCRIBE_ERR_OUTPUT_TRUNCATED &&
               ZI_OUTPUT_REPETITION == (int)TRANSCRIBE_ERR_OUTPUT_REPETITION,
               "Unexpected transcribe.cpp status codes");

int zi_abi_version(void) {
    return ZI_ABI_VERSION;
}

const char *zi_backend_version(void) {
    return transcribe_version();
}

const char *zi_backend_commit(void) {
    return transcribe_version_commit();
}

// The backend initializes these caller-owned structs. Check the loaded
// library before giving it a pointer to a possibly smaller allocation.
static bool matching_abi(void) {
    return transcribe_abi_struct_size(TRANSCRIBE_ABI_BACKEND_INIT_PARAMS) ==
               sizeof(struct transcribe_backend_init_params) &&
           transcribe_abi_struct_size(TRANSCRIBE_ABI_MODEL_LOAD_PARAMS) ==
               sizeof(struct transcribe_model_load_params) &&
           transcribe_abi_struct_size(TRANSCRIBE_ABI_SESSION_PARAMS) ==
               sizeof(struct transcribe_session_params) &&
           transcribe_abi_struct_size(TRANSCRIBE_ABI_RUN_PARAMS) ==
               sizeof(struct transcribe_run_params) &&
           transcribe_abi_struct_size(TRANSCRIBE_ABI_WORD) == sizeof(struct transcribe_word);
}

static bool cancelled(void *data) {
    zi_session *s = data;
    return atomic_load_explicit(&s->cancelled, memory_order_relaxed);
}

void zi_cancel(zi_session *s) {
    if (s) atomic_store_explicit(&s->cancelled, true, memory_order_relaxed);
}

void zi_clear_cancel(zi_session *s) {
    if (s) atomic_store_explicit(&s->cancelled, false, memory_order_relaxed);
}

void zi_close(zi_session *s) {
    if (!s) return;
    if (s->decoder) transcribe_session_free(s->decoder);
    if (s->model) transcribe_model_free(s->model);
    free(s);
}

const char *zi_message(int status) {
    return transcribe_status_string(status);
}

int zi_open_cohere(const char *path, int threads, zi_session **out) {
    if (!out) return TRANSCRIBE_ERR_INVALID_ARG;
    *out = NULL;
    if (!path || !*path || threads < 1 || threads > ZI_MAX_THREADS) return TRANSCRIBE_ERR_INVALID_ARG;
    if (!matching_abi()) return TRANSCRIBE_ERR_BAD_STRUCT_SIZE;
    struct transcribe_backend_init_params init;
    transcribe_backend_init_params_init(&init);
    // Restrict ggml to its CPU backend, including during module discovery.
    init.allowed_backends = TRANSCRIBE_BACKEND_MASK_CPU;
    int status = transcribe_init_backends_ex(&init);
    if (status) return status;
    zi_session *s = calloc(1, sizeof(*s));
    if (!s) return TRANSCRIBE_ERR_OOM;
    atomic_init(&s->cancelled, false);
    struct transcribe_model_load_params load;
    transcribe_model_load_params_init(&load);
    load.backend = TRANSCRIBE_BACKEND_CPU;
    load.no_mmap = false;
    status = transcribe_model_load_file(path, &load, &s->model);
    if (!status) {
        struct transcribe_session_params options;
        transcribe_session_params_init(&options);
        options.n_threads = threads;
        status = transcribe_session_init(s->model, &options, &s->decoder);
    }
    if (status) {
        zi_close(s);
        return status;
    }
    transcribe_set_abort_callback(s->decoder, cancelled, s);
    *out = s;
    return 0;
}

int zi_run(zi_session *s, const float *pcm, int samples, const char *language, int verbatim) {
    return zi_run_ex(s, pcm, samples, language, verbatim, 1);
}

int zi_run_ex(zi_session *s, const float *pcm, int samples, const char *language,
              int verbatim, int word_timestamps) {
    if (!s) return TRANSCRIBE_ERR_INVALID_ARG;
    s->has_result = false;
    s->words = 0;
    if (!pcm || samples <= 0) return TRANSCRIBE_ERR_INVALID_ARG;
    if (cancelled(s)) return TRANSCRIBE_ERR_ABORTED;
    struct transcribe_run_params run;
    transcribe_run_params_init(&run);
    run.language = language && *language ? language : NULL;
    run.timestamps = word_timestamps ? TRANSCRIBE_TIMESTAMPS_WORD : TRANSCRIBE_TIMESTAMPS_NONE;
    run.transcript_style = verbatim ? TRANSCRIBE_TRANSCRIPT_STYLE_VERBATIM
                                    : TRANSCRIBE_TRANSCRIPT_STYLE_CLEAN;
    int status = transcribe_run(s->decoder, pcm, samples, &run);
    if (status == ZI_OK || status == ZI_OUTPUT_TRUNCATED || status == ZI_OUTPUT_REPETITION) {
        const int count = word_timestamps ? transcribe_n_words(s->decoder) : 0;
        // JNI returns a pair of timestamps for each word in one signed-size array.
        if (count < 0 || count > INT_MAX / 2) return TRANSCRIBE_ERR_BACKEND;
        s->words = count;
        s->has_result = true;
    }
    return status;
}

const char *zi_full_text(const zi_session *s) {
    return s && s->has_result ? transcribe_full_text(s->decoder) : NULL;
}

const char *zi_detected_language(const zi_session *s) {
    return s && s->has_result ? transcribe_detected_language(s->decoder) : NULL;
}

int zi_word_count(const zi_session *s) {
    return s ? s->words : 0;
}

int zi_get_word(const zi_session *s, int index, zi_word *out) {
    if (!out) return TRANSCRIBE_ERR_INVALID_ARG;
    *out = (zi_word){0};
    if (index < 0 || index >= zi_word_count(s)) return TRANSCRIBE_ERR_INVALID_ARG;
    struct transcribe_word word;
    transcribe_word_init(&word);
    int status = transcribe_get_word(s->decoder, index, &word);
    if (!status) *out = (zi_word){word.text, word.t0_ms, word.t1_ms};
    return status;
}
