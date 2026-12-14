// SPDX-License-Identifier: GPL-3.0-or-later
// Synthetic byte-fallback vocabulary in CI, optional real Nano GGUF locally.
#include "arch/cohere_v2/text.h"
#include "gguf.h"
#include "transcribe-log.h"

#include <cassert>
#include <cstdio>

// The standalone tokenizer only logs on invalid model metadata.
void transcribe::log_msg(transcribe_log_level, const char *, ...) {}

// Identity charsmap, a word marker and UTF-8 byte fallback. One character
// deliberately has no label so we exercise align_row's loss case.
static gguf_context *fixture() {
    auto *ctx = gguf_init_empty();
    const uint8_t trie[] = {4, 0, 0, 0, 0, 0, 0, 0};
    gguf_set_arr_data(ctx, "tokenizer.ggml.precompiled_charsmap", GGUF_TYPE_UINT8, trie, sizeof(trie));
    gguf_set_val_u32(ctx, "tokenizer.ggml.unknown_token_id", 0);
    std::vector<std::string> tokens = {"<unk>", "▁", "空", "a", "b", "ab"};
    for (int i = 0; i < 256; ++i) {
        char name[8];
        std::snprintf(name, sizeof(name), "<0x%02X>", i);
        tokens.emplace_back(name);
    }
    std::vector<const char *> data;
    for (const auto &token : tokens) data.push_back(token.c_str());
    gguf_set_arr_str(ctx, "tokenizer.ggml.tokens", data.data(), data.size());
    const char *merges[] = {"a b"};
    gguf_set_arr_str(ctx, "tokenizer.ggml.merges", merges, 1);
    std::vector<int32_t> types(tokens.size(), 1), labels(tokens.size(), 7);
    types[0] = 2;
    labels[1] = labels[2] = -1;
    gguf_set_arr_data(ctx, "tokenizer.ggml.token_type", GGUF_TYPE_INT32, types.data(), types.size());
    gguf_set_arr_data(ctx, "stt.cohere_v2.ctc.token_to_label", GGUF_TYPE_INT32, labels.data(), labels.size());
    return ctx;
}

int main(int argc, char **argv) {
    using namespace transcribe::cohere_v2;
    auto *model = argc == 1 ? fixture() : gguf_init_from_file(argv[1], {true, nullptr});
    assert(model);
    TextProcessor processor;
    assert(processor.load(model) == TRANSCRIBE_OK);
    gguf_free(model);

    auto check = [&](std::string input, std::vector<std::string> expected, std::string lang = "auto") {
        std::vector<CtcWord> words;
        bool error = false;
        processor.map_to_ctc_labels(input, lang, words, error);
        assert(!error && words.size() == expected.size());
        std::string joined;
        for (size_t i = 0; i < words.size(); ++i) {
            assert(words[i].text == expected[i]);
            assert(!words[i].labels.empty());
            if (joined.size() < input.size() && input[joined.size()] == ' ') joined += ' ';
            joined += words[i].text;
        }
        assert(joined == input);
    };
    check("Hello 北京,您好!co-working again.", {"Hello", "北", "京,", "您", "好!", "co-working", "again."});
    check("北京,您好!", {"北", "京,", "您", "好!"});
    check("读《红楼梦》", {"读", "《红", "楼", "梦》"});
    check("你好(北京)", {"你", "好", "(北", "京)"});
    check("他说\"你好\"啊", {"他", "说", "\"你", "好\"", "啊"});
    check("他“说”话", {"他", "“说”", "话"});
    check("人々は", {"人", "々", "は"});
    check("2024年用iPhone北京", {"2024", "年", "用", "iPhone", "北", "京"});
    check("co-working北京", {"co-working", "北", "京"});
    check("北京", {"北京"}, "en");
    if (argc == 1) {
        check("ｶﾀㇰ〇〆", {"ｶ", "ﾀ", "ㇰ", "〇", "〆"});
        check("北空京", {"北空京"});
    }
}
