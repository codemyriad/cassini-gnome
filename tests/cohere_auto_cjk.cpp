// SPDX-License-Identifier: GPL-3.0-or-later
// Exercise the patched tokenizer with synthetic text and the real Nano vocabulary.
// See docs/cohere-final.md for the standalone build.
#include "arch/cohere_v2/text.h"
#include "gguf.h"
#include "transcribe-log.h"

#include <cassert>

// The standalone tokenizer only logs on invalid model metadata.
void transcribe::log_msg(transcribe_log_level, const char *, ...) {}

int main(int argc, char **argv) {
    using namespace transcribe::cohere_v2;
    assert(argc == 2);
    auto *model = gguf_init_from_file(argv[1], {true, nullptr});
    assert(model);
    TextProcessor processor;
    assert(processor.load(model) == TRANSCRIBE_OK);
    gguf_free(model);

    std::vector<CtcWord> words;
    bool error = false;
    processor.map_to_ctc_labels("Hello 北京，您好！co-working again.", "auto", words, error);
    const std::vector<std::string> expected = {"Hello", "北", "京,", "您", "好!", "co-working", "again."};
    assert(!error && words.size() == expected.size());
    for (size_t i = 0; i < words.size(); ++i) {
        assert(words[i].text == expected[i]);
        assert(!words[i].labels.empty());
    }
}
