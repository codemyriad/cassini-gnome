#include "inference.h"
#include <stddef.h>

int main(void) {
    zi_session *s = NULL;
    zi_word word;
    if (zi_abi_version() != ZI_ABI_VERSION || !zi_backend_version() || !zi_backend_commit()) return 10;
    if (zi_open_cohere("model.gguf", 0, &s) != ZI_INVALID_ARGUMENT || s) return 11;
    if (zi_open_cohere("model.gguf", ZI_MAX_THREADS + 1, &s) != ZI_INVALID_ARGUMENT || s) return 15;
    if (zi_open_cohere("model.gguf", 1, NULL) != ZI_INVALID_ARGUMENT) return 12;
    if (!zi_open_cohere(NULL, 1, &s) || s) return 1;
    if (!zi_run(NULL, NULL, 0, NULL, 0)) return 2;
    if (zi_word_count(NULL) || !zi_get_word(NULL, 0, &word)) return 3;
    if (word.text || word.start_ms || word.end_ms) return 13;
    if (zi_full_text(NULL) || zi_detected_language(NULL)) return 14;
    zi_cancel(NULL);
    zi_clear_cancel(NULL);
    zi_close(NULL);
    int status = zi_open_cohere("missing/model.gguf", 1, &s);
    // Missing file (3) or malformed input (4) depending on the pin. A backend
    // discovery error or ABI mismatch must not masquerade as a passing test.
    if ((status != 3 && status != 4) || s || !zi_message(status)) return 4;
    return 0;
}
