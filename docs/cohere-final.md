# GNOME Cohere final transcription

GNOME uses `cohere-vad-final-v1-cjk1` with the patched runtime and `cohere-vad-final-v1` with the original runtime for Cohere transcription, including manual transcription, transcription after Stop, and finalization after live recognition. The finalizer decodes each original SpeechGate span or reads its validated raw cache entry. It applies the usual word placement, presence filtering and low-speech fallback, then labels the emitted words with the offline language classifier. The saved meeting records the profile in `recordingDetails.writingDown.recognitionProfile`.

Existing transcripts retain their recorded profile. A new transcription uses the canonical profile regardless of any previous experimental setting. See the [shared transcription contract, §3.3](https://github.com/codemyriad/cassini-ux/blob/main/contract/TRANSCRIPTION-PARITY.md) and the [held-out comparison](cohere-final-results.md).

## Preview a local WAV

With GNOME's offline runtime, ORT, and weights available, run the production finalizer on a 16 or 48 kHz mono/stereo PCM16 WAV. The command writes the transcript to stdout.

```sh
ORT_DISABLE_TELEMETRY=1 PYTHONPATH=src python3 tools/cohere-final/preview.py \
  /path/to/audio.wav --vad /path/to/silero_vad.onnx
```

## Automatic mixed-script alignment

Rebuild the private runtime with `build-aux/build-transcribe-cpp.sh`. The patch to
`transcribe.cpp` 0.6.0 (`fcdf11ce`) splits decoded groups at Han and kana
boundaries before CTC alignment in automatic mode. Each unit gets its own
labels and audio boundaries. Latin subwords stay together. The same patch can
be applied to other builds at this pin without changing the C API, language
prompt, or speech segments. Existing transcripts keep their saved precision.

The patched runtime reports a `+zirmeto-cjk1` suffix through
`transcribe_version_commit()`. The worker uses that marker to select the
saved profile. If splitting leaves any unit without CTC labels, the runtime
aligns the original group intact. Opening brackets and quotes seek with the
following character. The reader, Find, copy, SRT and WebVTT skip punctuation
when deciding whether adjacent Han or kana items need a space.

The [proposed shared amendment](zirmeto-ux-auto-cjk.patch) applies to
`zirmeto-ux@9a53764d` and includes Stage 3c, the D47 reader rule and vectors.
Other apps need the reader rule before rollout of the patched bundle.

CI runs `bash build-aux/check-auto-cjk.sh "$src"` on a fresh patched source
tree with a synthetic GGUF vocabulary and no model weights.

To check the grouping offline with synthetic text, set `MODEL` to the Nano
Q4_K_M GGUF and `src` to the patched checkout (retain it with
`TRANSCRIBE_KEEP_BUILD=1 TRANSCRIBE_BUILD_DIR="$PWD/build/native"`, then set
`src=build/native/src`). From the repository root run

```sh
c++ -std=c++17 -I"$src/src" -I"$src/include" -I"$src/ggml/include" \
  tests/cohere_auto_cjk.cpp "$src/src/arch/cohere_v2/text.cpp" \
  -Ltranscribe/bundle -lggml-base -o "$src/check-auto"
LD_LIBRARY_PATH=transcribe/bundle "$src/check-auto" "$MODEL"
```
