# Pinned models

The model identities every Zirmeto app must agree on, so that the same audio gives the same words everywhere. This page is the short current state; the reasons are in `decisions/DECISIONS-UX.md` (D4, D5, D11.1, D75, D78, D86). Each app also records, in its own pin file, the SHA-256 of every binary it ships.

When a pin changes: change this page in the same pull request as the decision, then each app bumps its catalog, its CI model cache keys and its goldens.

## Rules

- **Downloaded models come only from `https://dist.gocassini.com`** (D4). A model is installed and identified by `(id, source_sha256)`. Every file is checked twice before use: the compressed SHA-256 after download, the uncompressed SHA-256 after decoding.
- **A changed model revision gets a new id**, never a new `source_sha256` under an existing id (D86). Old revisions stay on dist so that pinned builds keep working.
- **Bundled models are never downloaded at run time and never come from dist** (D5, D11.1, D75).
- Telemetry is off in every engine: `NEEDLE_TELEMETRY=0`, `DO_NOT_TRACK=1`, `ORT_DISABLE_TELEMETRY=1`.

## Parakeet Ultra int8 v2: the recommended model (D78, D86)

Downloaded from dist. Apps suggest it on every device that can run it; once it is installed and verified, new meetings use it.

| | |
|---|---|
| id | `parakeet-ultra-0.6b-int8-v2` |
| `source_sha256` | `50c15b94ea9cb1c2f8dbcdcbc0f15b450169154deeb206923cb5388f60892366` |
| Encoder object | `models/files/44060ee9be2ac23ace05d6ea1271dd4cdbb353ac4d822f36c51ce733142d31a0/encoder.int8.onnx.zst`, 452,843,967 bytes |
| Encoder, decoded | SHA-256 `f9a8af14deb2e5237eebb9dfb25126180614feaf835a03f307e4077eab247015`, 653,313,528 bytes |
| Decoder, joiner, tokens | the same objects as the previous id |
| Download / installed | 465,446,146 bytes / 671,608,018 bytes |
| Languages | 25 (`bg`, `cs`, `da`, `de`, `el`, `en`, `es`, `et`, `fi`, `fr`, `hr`, `hu`, `it`, `lt`, `lv`, `mt`, `nl`, `pl`, `pt`, `ro`, `ru`, `sk`, `sl`, `sv`, `uk`). [Upstream model card](https://huggingface.co/moondream/parakeet-ultra/blob/73175eb7aeb0d82f1e2a6b53b3aabc10a90bcd0b/README.md) |

The previous id, `parakeet-ultra-0.6b-int8` at `source_sha256` `18cb623004dd6c15999b93cb70b14d8a1f6e8f3a2a97ff733f104bfc3494f6a9`, stays on dist. An app keeps its entry only as long as it needs it to read or remove an existing install, and removes the old install once the new id is installed and verified.

Runtime: the Codemyriad sherpa-onnx fork. The reference pin is in `vectors/parakeet/pins.json` (`codemyriad/sherpa-onnx` `0c2ee3f3f5f16bb06d234a0f98632810296ba0eb`, tag `v1.13.7-cassini-parakeet-ultra-v1`). The v2 encoder needed no runtime change.

> **Evaluation (`D-1284`):** Cohere Transcribe 2 (2B) and its Nano sibling were compared with this model on AMI meeting audio in [`docs/COHERE-TRANSCRIBE-2.0-EVAL.md`](../docs/COHERE-TRANSCRIBE-2.0-EVAL.md). Verdict: defer. Parakeet Ultra int8 v2 stays the recommended model, and Nano is the candidate for a follow-up on the real corpus and on device.

## Cohere Transcribe 2 Nano Q4_K_M: optional model (`D-1287`, `D-1338`)

Downloaded from dist. Optional model offered alongside Whistle and Parakeet Ultra int8 v2; **does not** replace Parakeet Ultra int8 v2 as the recommended default. Full benchmark, word-timestamp verification, and `transcribe.cpp` C API contract are in [`docs/COHERE-TRANSCRIBE-2.0-NANO-Q4-POC.md`](../docs/COHERE-TRANSCRIBE-2.0-NANO-Q4-POC.md).

| | |
|---|---|
| id | `cohere-transcribe-2-nano-q4km-v1` |
| `source_sha256` (decoded GGUF) | `96685bb54510d43e6cd7c729d02931a232466721cc4de3cec5d5d4f3438bcf81` |
| Dist URL | `https://dist.gocassini.com/models/files/6cd765b832c189f93eedbc28c309ec7e38c057d359ca43e955660237a2848ef7/cohere-transcribe-2.0-nano-Q4_K_M.gguf.zst` |
| Compressed object | `models/files/6cd765b832c189f93eedbc28c309ec7e38c057d359ca43e955660237a2848ef7/cohere-transcribe-2.0-nano-Q4_K_M.gguf.zst`, 297,453,684 bytes (~297 MB / 284 MiB), SHA-256 `6cd765b832c189f93eedbc28c309ec7e38c057d359ca43e955660237a2848ef7` |
| Decoded file | `cohere-transcribe-2.0-nano-Q4_K_M.gguf`, 334,728,224 bytes (~335 MB / 319 MiB), SHA-256 `96685bb54510d43e6cd7c729d02931a232466721cc4de3cec5d5d4f3438bcf81` |
| Download / installed | 297,453,684 bytes / 334,728,224 bytes |
| Upstream weights / GGUF | `CohereLabs/cohere-transcribe-2.0-nano` (`5c711e69`) / `handy-computer/cohere-transcribe-2.0-nano-gguf` (`e964315c`, `general.architecture = "cohere_v2"`) |
| Runtime | `handy-computer/transcribe.cpp` `0.6.0` (`fcdf11ce`, MIT) + bundled `ggml` `1.1.0` (MIT) |
| Licence | Apache 2.0 (weights) + MIT (runtime) |
| Languages | 14 (`ar`, `de`, `el`, `en`, `es`, `fr`, `it`, `ja`, `ko`, `nl`, `pl`, `pt`, `vi`, `zh`) |

## Whistle: the included model (D5, D75, D78)

Bundled in every app where it runs, so Zirmeto writes a meeting down from the first minute without a download. It is the default only until the user has Parakeet, and it is never presented as the best quality.

| Part | Source | Revision | SHA-256 |
|---|---|---|---|
| Weights `whistle.cact` (16.9 MB) | huggingface.co/Cactus-Compute/whistle | `ca5287601bef25af26dcf2e1b2bdc0843a7c19e5` | `b6e02f048568ac5d01a2042556c658061e699acbc0aa2a1439f52f3d461dffeb` |
| Engine needle 3.3.0 | huggingface.co/Cactus-Compute/needle3 | `93e88ede867e4311c39151285e74df513e4b835b` | per platform, in each app's pin file |

Whistle supports seven languages (`de`, `en`, `es`, `fr`, `it`, `nl`, `pl`), as listed in `models.whistle.description.short` in the [shared catalog](../strings/strings.json).

Whistle and its runtime must stay lighter than sherpa-onnx plus Parakeet. Packages ship a private pinned ONNX Runtime, never a system copy.

## Silero VAD: bundled with the pipeline (D11.1)

`silero_vad.onnx` (**v6.3**) from `snakers4/silero-vad` at `63d4a2a7bfce8cd9bb39ed8fa0afcb5236d73e01`, `2,204,103` bytes, SHA-256 `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31`. Fetched at build time only.

- **Bundled `SpeechGate` (GNOME & macOS Whistle + Parakeet; iOS & Android Whistle):** hysteresis thresholds remain **`0.50` idle / `0.35` active** (2-of-3 voiced votes).
- **Mobile `sherpa-onnx` Parakeet (`SpeechFeed`, iOS & Android):** uses `dist.gocassini.com`'s `silero-vad` v6.3 artifact (`6f3f95fb26aa9f1b4418ff4f49463d6e6cf1ee0bd7a9f276ffe6d7b032435e78`, `1,914,337` bytes seekable zstd; decodes to the same `2,204,103`-byte v6.3 ONNX `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31`) with threshold **`0.30`**.

The input to the VAD passes through the fixed high-pass `silero-input-hpf-butter2-100hz-v1` of `vectors/dc/README.md` (D26.1), and 48 kHz audio is resampled with the fixed filter in `vectors/whistle/fir-48k-16k.json`.

> **Evaluation (`D-1221`):** Upgrading both the bundled VAD and mobile Parakeet's dist `silero-vad` to **v6.3** (`63d4a2a7bfce8cd9bb39ed8fa0afcb5236d73e01`) is recommended in [`docs/SILERO-VAD-V6.3-EVAL.md`](../docs/SILERO-VAD-V6.3-EVAL.md). The v6.2.1 pin above remains active until Wave 0 (`D-1222`) regenerates the shared goldens.

## Telling speakers apart

The diarization pins and the fixture audio are in `vectors/diarization/` (D24).

## EmbeddingGemma 2 text retrieval (D119, D119.1)

| Catalog id | Consumers | Download / installed | Dist revision |
|---|---|---|---|
| `embeddinggemma-2-text-int8` | GNOME, macOS, iOS, Android, Nextcloud | 288,733,465 / 318,909,106 bytes | `89cef0454bc6e723f9f7fc53df0e2c881ba672fd00d8678c02d677f0b1ebee2c` |

Apache-2.0 dynamic-int8 text ONNX export from EmbeddingGemma 2 (`onnx-community/embeddinggemma-2-ONNX@daa72c51`), paired with its SentencePiece BPE `tokenizer.model` and the r2 retrieval prompts. Per **D119.1** (Option A, 11 Dec 2026), all five platforms share this single `int8` bundle; mobile runs at batch size one, serialized with ASR and diarization. See [semantic search](SEMANTIC-SEARCH.md).

### Shared download

Install all three seekable Zstandard objects under their decoded filenames in the same directory. The graph references its external weights by filename. The compressed SHA-256 is the 64-character directory name in each URL.

| Live object | Compressed bytes | Decoded bytes | Decoded SHA-256 |
|---|---:|---:|---|
| [model_quantized.onnx.zst](https://dist.gocassini.com/models/files/8f912d26b82373cdfd247def50560fd557ff8aa4b1577f2b6c00420c7dd29019/model_quantized.onnx.zst) | 24,610 | 495,165 | `d06edd601f851c633a2519304cbeb8dc6170d7ceb61b436625c17fb9b6e74953` |
| [model_quantized.onnx_data.zst](https://dist.gocassini.com/models/files/27f17e9f046dbcd0d65ebc770eb1b365423428c7c747bbdc902272187cdf7b43/model_quantized.onnx_data.zst) | 286,514,764 | 313,724,928 | `278a7ff1248c3618e4bd11a607fc54f7bdc7778854230f3956d3f86bd9db4f3b` |
| [tokenizer.model.zst](https://dist.gocassini.com/models/files/c6886ebe170620f8d875a316b36427438babecaa2137a34e183ff4e4775220d8/tokenizer.model.zst) | 2,194,091 | 4,689,013 | `e594c8a90eb08d8bda498ff4747977dc827ae0c3c56b5c0d41a605a22d02ef03` |

### Release probe (D-1395)

With the desktop tokenizer, all four prompted SentencePiece sequences (BOS and EOS included) matched the [Nextcloud fp32 probe](https://github.com/codemyriad/gocassini/blob/6828ceb360603bf4adaa2f21125b06d3c35d5b17/cassini-go-recorder/internal/topics/probe_golden.json) exactly. Using Linux x86-64 ONNX Runtime 1.32.0 CPU, batch size one, empty multimodal inputs and the probe's clustering prompt, the 768d `sentence_embedding` cosines were:

| Candidate at `daa72c51243991dfcaf9f9137d2c573d8f7790c0` | English | Italian | German | Japanese |
|---|---:|---:|---:|---:|
| Desktop `model_quantized.onnx` | 0.999963 | 0.999950 | 0.999958 | 0.999954 |
| Mobile candidate `model_q4.onnx` | 0.991814 | 0.988315 | 0.990623 | 0.985133 |

On 2026-12-11, all three mobile candidates ran `MatMulNBits` inference on the Linux x86-64 CPU builds of ORT **1.23.2** and **1.27.1**, at batch size one. The pinned tokenizer produced the exact reference IDs for all four texts. The table gives the lowest 768d fp32-reference cosine across those texts on each runtime (Japanese in every case).

| Mobile candidate from the same upstream revision | ORT 1.23.2 | ORT 1.27.1 |
|---|---:|---:|
| Upstream `model_q4.onnx` | 0.985133 | 0.985133 |
| Upstream `model_q4f16.onnx` | 0.985480 | 0.985480 |
| Local 4-bit export from `model_fp16.onnx` | 0.987370 | 0.987370 |

The local export used ORT 1.23.2's `onnxruntime.quantization.matmul_nbits_quantizer` with `--bits 4 --block_size 16 --op_types_to_quantize MatMul Gather` and default asymmetric quantization. Because all three 4-bit candidates fell below the 0.9995 fp32-parity floor on every text while `model_quantized.onnx` (`int8`) passed (`>= 0.99995`), **D119.1** retires the 4-bit mobile tier and unifies iOS and Android on `embeddinggemma-2-text-int8` (`89cef045…`). The [D119 vectors](../vectors/semantic-search/) separately check 256d MRL int8 truncation, rounding and cosine using synthetic model outputs.

Use `models.semanticSearch.name` for the Settings row, `format.size.download` for its compressed size and the existing model download actions and progress strings.

## Optional text-only title refinement (D-1530)

**Public URL verified; explicit opt-in downloads enabled** on devices with a compatible local runtime and sufficient memory/disk (never auto-install). Verify against the immutable compressed and decoded SHA-256 hashes below. This release pin is
for [standalone Stage 2 refinement](LOCAL-LLM-TIERS.md#standalone-title-refinement-d-1530)
only. Use `thinking_budget=0` and no `mmproj`.

| Field | Pin |
| --- | --- |
| Model ID | `qwen3.5-0.8b-q4_k_m` |
| Installed filename | `qwen3.5-0.8b-q4_k_m.gguf` |
| URL | `https://dist.gocassini.com/models/files/9f4064917fca2efcf8741db875a9c0ff0920264200dbd8dbd27e3ff63df79a28/qwen3.5-0.8b-q4_k_m.gguf.zst` |
| Compressed bytes | `519806807` |
| Compressed SHA-256 | `9f4064917fca2efcf8741db875a9c0ff0920264200dbd8dbd27e3ff63df79a28` |
| Decoded bytes | `532517120` |
| Decoded SHA-256 (`source_sha256`) | `bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517` |
