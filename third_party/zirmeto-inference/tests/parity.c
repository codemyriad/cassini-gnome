// Optional integration test. Supply a local pinned model and a short speech
// clip as raw mono little-endian 16 kHz float32. Never write the transcript.
#define _POSIX_C_SOURCE 200809L
#include "inference.h"
#include <transcribe.h>

#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr, "Parity check failed at line %d: %s\n", __LINE__, #expr); exit(1); \
} } while (0)

static int same(const char *a, const char *b) {
    return (!a || !b) ? (a == b) : strcmp(a, b) == 0;
}

#ifdef ZI_ENCODER_CANCEL_TEST
// A 32-token context cannot reach this count by polling between tokens.
// Fire exactly once to expose any attempt to swallow a batch cancellation.
static bool abort_in_encoder(void *counter) {
    return ++*(int *)counter == 64;
}

static void check_encoder_cancel(struct transcribe_model *model, const float *pcm, int samples) {
    struct transcribe_session_params options;
    transcribe_session_params_init(&options);
    options.n_ctx = 32;
    options.n_threads = 4;
    struct transcribe_session *first = NULL, *second = NULL;
    CHECK(transcribe_session_init(model, &options, &first) == TRANSCRIBE_OK);
    CHECK(transcribe_session_init(model, &options, &second) == TRANSCRIBE_OK);
    struct transcribe_run_params run;
    transcribe_run_params_init(&run);
    const int n = samples < 16000 ? samples : 16000;

    for (int batch = 0; batch <= 1; ++batch) {
        int polls = 0;
        transcribe_set_abort_callback(first, abort_in_encoder, &polls);
        int status = batch ? transcribe_run_batch(first, &pcm, &n, 1, &run)
                           : transcribe_run(first, pcm, n, &run);
        CHECK(status == TRANSCRIBE_ERR_ABORTED && transcribe_was_aborted(first));
        if (batch) CHECK(transcribe_batch_status(first, 0) == TRANSCRIBE_ERR_ABORTED);
        CHECK(polls == 64);

        // The second session uses the same model-owned CPU backend. It must
        // never call the previous session's callback, even while still armed.
        status = transcribe_run(second, pcm, n, &run);
        CHECK(status == TRANSCRIBE_OK || status == TRANSCRIBE_ERR_OUTPUT_TRUNCATED);
        CHECK(!transcribe_was_aborted(second) && polls == 64);
        transcribe_set_abort_callback(first, NULL, NULL);
        status = transcribe_run(first, pcm, n, &run);
        CHECK(status == TRANSCRIBE_OK || status == TRANSCRIBE_ERR_OUTPUT_TRUNCATED);
        CHECK(!transcribe_was_aborted(first));
    }
    transcribe_session_free(second);
    transcribe_session_free(first);
}
#endif

static void *cancel_later(void *session) {
    const struct timespec delay = {0, 10000000};
    nanosleep(&delay, NULL);
    zi_cancel(session);
    return NULL;
}

static void interrupt_run(zi_session *session, const float *pcm, int samples) {
    // Keep the run long enough for a second thread to interrupt it even
    // when the supplied test clip is very short.
    const int count = 15 * 16000;
    float *long_clip = malloc(count * sizeof(float));
    CHECK(long_clip);
    for (int i = 0; i < count; ++i) long_clip[i] = pcm[i % samples];
    pthread_t thread;
    CHECK(pthread_create(&thread, NULL, cancel_later, session) == 0);
    int status = zi_run(session, long_clip, count, NULL, 0);
    CHECK(pthread_join(thread, NULL) == 0);
    CHECK(status == ZI_ABORTED && !zi_word_count(session) && !zi_full_text(session));
    free(long_clip);
}

static void compare(zi_session *session, struct transcribe_session *reference,
                    const float *pcm, int samples, int verbatim, int times) {
    struct transcribe_run_params params;
    transcribe_run_params_init(&params);
    params.timestamps = times ? TRANSCRIBE_TIMESTAMPS_WORD : TRANSCRIBE_TIMESTAMPS_NONE;
    params.transcript_style = verbatim ? TRANSCRIBE_TRANSCRIPT_STYLE_VERBATIM : TRANSCRIBE_TRANSCRIPT_STYLE_CLEAN;
    params.language = NULL;
    int status = transcribe_run(reference, pcm, samples, &params);
    CHECK(status == ZI_OK);
    int result = times ? zi_run(session, pcm, samples, "", verbatim)
                       : zi_run_ex(session, pcm, samples, NULL, verbatim, 0);
    CHECK(result == status);
    CHECK(same(zi_full_text(session), transcribe_full_text(reference)));
    CHECK(same(zi_detected_language(session), transcribe_detected_language(reference)));
    int count = zi_word_count(session);
    CHECK(times ? count > 0 && count == transcribe_n_words(reference) : count == 0);
    zi_word word;
    for (int i = 0; i < count; ++i) {
        struct transcribe_word expected;
        transcribe_word_init(&expected);
        CHECK(transcribe_get_word(reference, i, &expected) == TRANSCRIBE_OK);
        CHECK(zi_get_word(session, i, &word) == ZI_OK);
        CHECK(same(word.text, expected.text));
        CHECK(word.start_ms == expected.t0_ms && word.end_ms == expected.t1_ms);
    }
    CHECK(zi_get_word(session, count, &word) == ZI_INVALID_ARGUMENT && !word.text);
}

int main(int argc, char **argv) {
    const char *path = argc > 1 ? argv[1] : getenv("ZI_TEST_GGUF");
    const char *audio = argc > 2 ? argv[2] : getenv("ZI_TEST_PCM");
    if (!path || !audio) return 77;
    FILE *f = fopen(audio, "rb");
    CHECK(f && fseek(f, 0, SEEK_END) == 0);
    long bytes = ftell(f);
    CHECK(bytes > 0 && bytes % sizeof(float) == 0 && bytes <= 30 * 16000 * (long)sizeof(float));
    rewind(f);
    float *pcm = malloc(bytes);
    CHECK(pcm && fread(pcm, 1, bytes, f) == (size_t)bytes);
    fclose(f);
    int samples = (int)(bytes / sizeof(float));

    zi_session *session = NULL;
    CHECK(zi_open_cohere(path, 2, &session) == ZI_OK && session);
    CHECK(!zi_word_count(session) && !zi_full_text(session));
    struct transcribe_model_load_params load;
    transcribe_model_load_params_init(&load);
    load.backend = TRANSCRIBE_BACKEND_CPU;
    load.no_mmap = false;
    struct transcribe_model *model = NULL;
    CHECK(transcribe_model_load_file(path, &load, &model) == TRANSCRIBE_OK);
    struct transcribe_session_params options;
    transcribe_session_params_init(&options);
    options.n_threads = 2;
    struct transcribe_session *reference = NULL;
    CHECK(transcribe_session_init(model, &options, &reference) == TRANSCRIBE_OK);

#ifdef ZI_ENCODER_CANCEL_TEST
    check_encoder_cancel(model, pcm, samples);
#endif
    compare(session, reference, pcm, samples, 0, 1);
    interrupt_run(session, pcm, samples);
    for (int i = 0; i < 2; ++i) {
        CHECK(zi_run(session, pcm, samples, NULL, 0) == ZI_ABORTED);
        CHECK(!zi_full_text(session) && !zi_detected_language(session) && !zi_word_count(session));
    }
    zi_clear_cancel(session);
    compare(session, reference, pcm, samples, 1, 1);
    CHECK(zi_run(session, NULL, samples, NULL, 0) == ZI_INVALID_ARGUMENT);
    CHECK(!zi_full_text(session) && !zi_word_count(session));
    compare(session, reference, pcm, samples, 0, 0);
    transcribe_session_free(reference);
    transcribe_model_free(model);
    zi_close(session);
    free(pcm);
    puts("Text, language, timed words, cancellation and session reuse passed.");
    return 0;
}
