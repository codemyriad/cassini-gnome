// Compare repeated CPU decodes on Linux and Android without printing any text.
// One model per process, one warm-up per clip. Keep file I/O and result checks
// outside the timed section and expose individual measurements for paired runs.
#define _POSIX_C_SOURCE 200809L
#include "inference.h"

#include <errno.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static void fail(const char *message) {
    fprintf(stderr, "%s\n", message);
    exit(1);
}

static int positive(const char *input, int limit) {
    char *end;
    errno = 0;
    long n = strtol(input, &end, 10);
    if (errno || *end || n <= 0 || n > limit) fail("Integer argument outside the supported range");
    return (int)n;
}

static double milliseconds(clockid_t clock) {
    struct timespec t;
    if (clock_gettime(clock, &t)) fail("Clock unavailable");
    return (double)t.tv_sec * 1000.0 + (double)t.tv_nsec * 0.000001;
}

static float *read_pcm(const char *path, int *samples) {
    FILE *f = fopen(path, "rb");
    if (!f || fseek(f, 0, SEEK_END)) fail("Cannot open a seekable PCM input");
    long length = ftell(f);
    if (length <= 0 || length > 30 * 16000 * (long)sizeof(float) || length % (long)sizeof(float))
        fail("Expected up to 30 seconds of raw mono float32 audio at 16 kHz");
    rewind(f);
    *samples = (int)(length / (long)sizeof(float));
    float *pcm = malloc((size_t)length);
    if (!pcm || fread(pcm, 1, (size_t)length, f) != (size_t)length) fail("Cannot read PCM");
    fclose(f);
    for (int i = 0; i < *samples; ++i)
        if (!isfinite(pcm[i])) fail("PCM contains a non-finite value");
    return pcm;
}

static char *copy_text(const char *s) {
    if (!s) return NULL;
    char *copy = strdup(s);
    if (!copy) fail("Cannot copy recognition result");
    return copy;
}

static int same_text(const char *a, const char *b) {
    return (!a || !b) ? a == b : strcmp(a, b) == 0;
}

static void benchmark(zi_session *session, const char *path, int clip, int passes, int verbatim) {
    int samples, count = 0;
    float *pcm = read_pcm(path, &samples);
    char *text = NULL, *language = NULL;
    zi_word *expected = NULL;

    for (int pass = 0; pass <= passes; ++pass) {
        const double cpu_start = milliseconds(CLOCK_PROCESS_CPUTIME_ID);
        const double start = milliseconds(CLOCK_MONOTONIC);
        int status = zi_run(session, pcm, samples, NULL, verbatim);
        const double wall = milliseconds(CLOCK_MONOTONIC) - start;
        const double cpu = milliseconds(CLOCK_PROCESS_CPUTIME_ID) - cpu_start;
        if (status != ZI_OK) fail(zi_message(status));

        if (!pass) {
            text = copy_text(zi_full_text(session));
            language = copy_text(zi_detected_language(session));
            count = zi_word_count(session);
            if (count) {
                expected = calloc((size_t)count, sizeof(*expected));
                if (!expected) fail("Cannot save reference words");
            }
        } else if (count != zi_word_count(session) || !same_text(text, zi_full_text(session)) ||
                   !same_text(language, zi_detected_language(session))) {
            fail("Recognition result changed between passes");
        }
        for (int i = 0; i < count; ++i) {
            zi_word word;
            if (zi_get_word(session, i, &word) != ZI_OK) fail("Cannot retrieve a word");
            if (!pass) {
                expected[i] = word;
                expected[i].text = copy_text(word.text);
            } else if (expected[i].start_ms != word.start_ms || expected[i].end_ms != word.end_ms ||
                       !same_text(expected[i].text, word.text)) {
                fail("Word or timestamp changed between passes");
            }
        }
        printf("{\"clip\":%d,\"samples\":%d,\"pass\":%d,\"wallMs\":%.3f,\"cpuMs\":%.3f,\"words\":%d}\n",
               clip, samples, pass, wall, cpu, count);
        fflush(stdout);
    }
    for (int i = 0; i < count; ++i) free((void *)expected[i].text);
    free(expected);
    free(language);
    free(text);
    free(pcm);
}

int main(int argc, char **argv) {
    if (argc < 6 || (strcmp(argv[3], "clean") && strcmp(argv[3], "verbatim"))) {
        fputs("Usage: zi-benchmark THREADS PASSES clean|verbatim MODEL.gguf CLIP.f32 [CLIP.f32 ...]\n", stderr);
        return 2;
    }
    const int threads = positive(argv[1], ZI_MAX_THREADS);
    const int passes = positive(argv[2], 1000);
    const int verbatim = strcmp(argv[3], "verbatim") == 0;
    if (zi_abi_version() != ZI_ABI_VERSION) fail("Incompatible Zirmeto Inference ABI");
    zi_session *session = NULL;
    const double start = milliseconds(CLOCK_MONOTONIC);
    int status = zi_open_cohere(argv[4], threads, &session);
    const double open = milliseconds(CLOCK_MONOTONIC) - start;
    if (status != ZI_OK) fail(zi_message(status));
    printf("{\"abi\":%d,\"threads\":%d,\"passes\":%d,\"style\":\"%s\",\"openMs\":%.3f}\n",
           ZI_ABI_VERSION, threads, passes, argv[3], open);
    for (int i = 5; i < argc; ++i) benchmark(session, argv[i], i - 5, passes, verbatim);
    zi_close(session);
    return 0;
}
