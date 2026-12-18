#ifndef ZIRMETO_INFERENCE_H
#define ZIRMETO_INFERENCE_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

#define ZI_ABI_VERSION 1
#define ZI_MAX_THREADS 512

// Other backend errors are passed through to zi_message.
enum {
    ZI_OK = 0,
    ZI_INVALID_ARGUMENT = 1,
    ZI_OUT_OF_MEMORY = 7,
    ZI_ABORTED = 13,
    ZI_OUTPUT_TRUNCATED = 18,
    ZI_OUTPUT_REPETITION = 19,
};

int zi_abi_version(void);
const char *zi_backend_version(void);
const char *zi_backend_commit(void);
const char *zi_message(int status);

typedef struct zi_session zi_session;
typedef struct {
    const char *text;
    int64_t start_ms, end_ms;
} zi_word;

// Each session owns one memory-mapped Cohere model and one reusable decoder.
// Serialize calls per session except zi_cancel. Join callers before zi_close.
// On failure a non-null out is set to NULL.
int zi_open_cohere(const char *gguf, int threads, zi_session **out);
void zi_close(zi_session *session);

// Supply mono 16 kHz float PCM. NULL or empty language enables automatic detection.
// zi_run requests word timestamps. Use zi_run_ex to opt out when only text is needed.
int zi_run(zi_session *session, const float *pcm, int samples, const char *language, int verbatim);
int zi_run_ex(zi_session *session, const float *pcm, int samples, const char *language,
              int verbatim, int word_timestamps);
// Cancellation stays set until cleared between runs.
void zi_cancel(zi_session *session);
void zi_clear_cancel(zi_session *session);

// ZI_OK publishes a complete result. ZI_OUTPUT_TRUNCATED and ZI_OUTPUT_REPETITION
// publish partial results. All other statuses hide the previous result, including
// on cancellation. Text is borrowed UTF-8 until the next run or close. Language may
// be NULL or empty when the backend cannot identify it.
const char *zi_full_text(const zi_session *session);
const char *zi_detected_language(const zi_session *session);
int zi_word_count(const zi_session *session);
int zi_get_word(const zi_session *session, int index, zi_word *out);

#ifdef __cplusplus
}
#endif
#endif
