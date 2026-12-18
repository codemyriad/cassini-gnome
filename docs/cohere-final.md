# GNOME Cohere final transcription

GNOME uses `cohere-vad-final-v1-cjk1` with the patched runtime and `cohere-vad-final-v1` with the original runtime for Cohere transcription, including manual transcription, transcription after Stop, and finalization after live recognition. The finalizer decodes each original SpeechGate span or reads its validated raw cache entry. It applies the usual word placement, presence filtering and low-speech fallback, then labels the emitted words with the offline language classifier. The saved meeting records the profile in `recordingDetails.writingDown.recognitionProfile`.

Existing transcripts retain their recorded profile. A new transcription uses the canonical profile regardless of any previous experimental setting. See the [shared transcription contract, §3.3](https://github.com/codemyriad/cassini-ux/blob/main/contract/TRANSCRIPTION-PARITY.md) and the [held-out comparison](cohere-final-results.md).

## Preview a local WAV

With GNOME's offline runtime, ORT, and weights available, run the production finalizer on a 16 or 48 kHz mono/stereo PCM16 WAV. The command writes the transcript to stdout.

```sh
ORT_DISABLE_TELEMETRY=1 PYTHONPATH=src python3 tools/cohere-final/preview.py \
  /path/to/audio.wav --vad /path/to/silero_vad.onnx
```

## Build and measure offline inference

The x86-64 packages build the pinned [Zirmeto Inference source](../third_party/zirmeto-inference)
and a private CPU-only transcribe.cpp bundle. The GTK process never loads a native
speech engine. The Cohere child selects a CPU module at runtime. Parakeet
Ultra runs through sherpa-onnx. Each child loads its recognizer while the
main thread prepares Silero. For both recognizers, the parent and worker check the
[installed revision and weight sizes](models.md#reusing-installed-speech-models)
without hashing all the weights again.

On machines with more than four physical cores, Cohere can use up to eight
workers. Each extra worker needs a distinct physical core and room in the
logical CPU budget after leaving two logical CPUs free. The worker respects
process affinity and the cgroup CPU quota. If the physical topology is
unavailable, it keeps the original four-thread ceiling.

Fetch the pinned source once, then build without network access. The build prints
the path of the retained patched source for the alignment check below.

```sh
build-aux/transcribe-cache.sh
TRANSCRIBE_KEEP_BUILD=1 build-aux/build-transcribe-cpp.sh \
  "$PWD/transcribe/bundle" "$PWD/.transcribe-cache/transcribe.cpp.tar.gz"
```

For Meson package builds enable both `-Dwhistle=enabled` and
`-Dtranscribe=enabled`. Only the runtime ships in the package. Obtain model
weights separately through the normal download flow.

To compare runs use identical 16 kHz mono PCM16 WAVs in the same order. Set
`MODEL` to the verified GGUF and `WHISTLE` to the installed Whistle bundle.
For the worker measurement point `PYTHONPATH` at the matching installed
`share/zirmeto` directory so the worker can locate the private ONNX Runtime.

```sh
export ZIRMETO_TRANSCRIBE_BUNDLE="$PWD/transcribe/bundle"
export ORT_DISABLE_TELEMETRY=1
PYTHONPATH=src python3 tools/cohere-final/benchmark.py \
  --model "$MODEL" --runs 4 --style clean ./*.wav
PYTHONPATH=/usr/share/zirmeto python3 tools/cohere-final/benchmark.py \
  --model "$MODEL" --bundle "$WHISTLE" --runs 4 --style clean ./*.wav
```

Repeat with `--style verbatim`. Direct runs load once and time each clip with
a warm model. With `--bundle`, the tool first authenticates the GGUF by SHA-256
and prepares a temporary model store under `$XDG_CACHE_HOME` (default
`~/.cache`). It links the weights when possible and copies them otherwise.
This setup takes place before timing. Each run then starts a fresh child and
includes the normal installed-model checks, VAD and finalization.
The report separates initial parent inspection,
worker readiness and total job time. Compare output digests **within each mode
and style** before comparing timings. Neither transcripts nor input paths appear
in the JSON. Alternate builds on an idle machine and report the median, CPU,
thread count and total audio duration.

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
Q4_K_M GGUF and `src` to the retained patched source directory printed by the
build above. From the repository root run

```sh
c++ -std=c++17 -I"$src/src" -I"$src/include" -I"$src/ggml/include" \
  tests/cohere_auto_cjk.cpp "$src/src/arch/cohere_v2/text.cpp" \
  -Ltranscribe/bundle -l:libggml-base.so.1 -o "$src/check-auto"
LD_LIBRARY_PATH=transcribe/bundle "$src/check-auto" "$MODEL"
```
