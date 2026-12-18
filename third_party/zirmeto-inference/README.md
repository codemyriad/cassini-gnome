# zirmeto-inference

Shared C11 interface and CPU kernels for offline Cohere Transcribe 2 Nano
Q4_K_M on GNOME (Linux x86-64) and Android (arm64-v8a). The apps own downloads,
integrity checks, SpeechGate, recording, transcript layout and their respective
Python and JNI bindings. Both retain their sherpa-onnx engines for Parakeet.
The Mac and iOS apps share the CPU decoder, Arm kernels and Metal shader
loading policy through their pinned transcribe.cpp builds.

## Build with an existing library

Supply matching transcribe.cpp 0.6.0 headers and libraries. This mode does
not patch the supplied backend. A parent CMake project may instead define
the `transcribe` target, add this directory and link `Zirmeto::Inference`.

```sh
cmake -S . -B build -DBUILD_SHARED_LIBS=ON \
  -DTRANSCRIBE_INCLUDE_DIR="$BASE/src/include" \
  -DTRANSCRIBE_LIBRARY="$BASE/lib/libtranscribe.so"
cmake --build build
ctest --test-dir build --output-on-failure
```

## Build the optimized backend

The apps pin [transcribe.cpp 0.6.0 with ggml 1.1.0](https://github.com/handy-computer/transcribe.cpp/tree/fcdf11ce393741db1bf7a84c9d3b6d74c6684866).
Apply the app's mixed-script alignment patch to the clean extracted tree
first when building for the app. Each app keeps its existing transcript and
cache compatibility rules. The CPU patches then apply with no fuzz.
For a standalone Linux build from the same upstream archive run

```sh
set -eu
mkdir -p build
rev=fcdf11ce393741db1bf7a84c9d3b6d74c6684866
curl -fL "https://github.com/handy-computer/transcribe.cpp/archive/$rev.tar.gz" -o build/source.tar.gz
echo '2549f11a50447b95db742844b0c1f7c9eb4a9fa9408aa23ff800e34aa7a1a8a2  build/source.tar.gz' | sha256sum -c -
mkdir -p build/src
tar -xzf build/source.tar.gz --strip-components=1 -C build/src
for patch in transcribe-cpu-pool cpu-encoder-cancel cpu x86_64; do
  patch --batch --fuzz=0 -p1 -d build/src < "patches/$patch.patch"
done
cmake -S . -B build/linux -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DZI_TRANSCRIBE_SOURCE="$PWD/build/src"
cmake --build build/linux --parallel 4
ctest --test-dir build/linux --output-on-failure
```

Linux stages the shared library and CPU modules together in `build/linux/lib`.
ggml scores modules at runtime, including a baseline without AVX. Android
uses `transcribe-cpu-pool.patch`, `cpu-encoder-cancel.patch`, `cpu.patch` and
`arm64.patch` with the NDK toolchain, building a static archive that links
into the application's JNI library. Neither platform requires GPU drivers.

On Android, ggml checks CPU features once at initialization. Baseline
Armv8 devices use NEON. With `HWCAP_ASIMDDP`, ggml uses dot products for
Q4_K and Q5_K vectors and four-frame tiles. If `HWCAP2_I8MM` is also set,
eligible tiles instead use signed 8-bit matrix multiplication (SMMLA).
Single-token decoding keeps the dot product path. Only the separate
matrix object compiles with `+i8mm`.

For paired benchmarks, `-DZI_DOTPROD_REFERENCE=ON` leaves out the I8MM
object. `-DZI_PORTABLE_REFERENCE=ON` skips all the Android CPU overrides.
For a normal build both switches are off. With `-DZI_KERNEL_TESTS=ON`,
run `check-cohere-kernels` under `qemu-aarch64` with `-cpu cortex-a53`,
`-cpu cortex-a76` and `-cpu max` to verify the three paths respectively.

The standalone `transcribe-cpu-pool.patch` reuses a ggml worker pool across
the graphs in one CPU decode and releases it on return. It is also suitable
for mixed Metal and CPU builds because it skips non-CPU backends.
`cpu-encoder-cancel.patch` lets the CPU backend poll between encoder
graph nodes. It removes the callback before returning from the encoder,
including on failure, so another session can safely use the model.

The `cpu.patch` file exposes a fused first convolution through the active CPU
backend. AVX2 and NEON each reproduce the reduction order of
their own original kernel. Other CPU variants use ggml's normal convolution.

The Haswell and Alder Lake modules pack 16 frames together for Q4_K and
Q5_K products. Each eight-byte slice of weights is shared by all 16 frames.
Integer products fit in signed 16-bit lanes before scaling and summation.
The minimum correction and both fused floating-point operations follow
ggml's AVX2 order. The baseline, Sandy Bridge and AVX-512 modules keep
their own layouts. Tests compare partial bands, multiple K blocks and
routed matrices with ggml's reference path at several thread counts.

Platform-specific kernels stay in this project so performance work can be
tested at one source revision across apps.

## Results and tests

The ABI and ownership rules are in [inference.h](inference.h). Opening the
first session fixes the transcribe.cpp backend allowlist to CPU for the process.
Use a dedicated worker when another library needs a different allowlist. A session
can process multiple clips. Serialize its calls except for `zi_cancel`, join
a running call before `zi_close`, and use `zi_clear_cancel` before reuse.
Partial results on truncation or repetition are available with their status.
Failed and cancelled calls invalidate the previous transcript. No input or
word text is copied by the shared adapter.

CTest runs the smoke test without weights. Set `ZI_TEST_GGUF` to a trusted
local GGUF and `ZI_TEST_PCM` to a short spoken clip (up to 30 seconds,
16 kHz mono float32 little-endian without a WAV header) to enable the parity
test. It compares the direct backend with the shared API including both
styles, text-only output, every timed word, in-flight cancellation and reuse.
The tests never download weights. The apps also run `tests/x86_64.cpp`
and `tests/arm64.c` with synthetic tensors to check the packaged CPU paths.

## Measure the shared CPU path

Configure a standalone Linux or Android build with `-DZI_BUILD_BENCHMARK=ON`.
Use an already verified local GGUF and one or more spoken clips in the same
raw float32 format as the parity test. These commands run six measured
passes per clip on Linux with four threads.

```sh
cmake --build build/linux --target zi-benchmark
build/linux/zi-benchmark 4 6 clean weights.gguf short.f32 long.f32 > clean.jsonl
```

The Android target links statically. Run it in an isolated test directory
on the phone with the same arguments. Choose `clean` or `verbatim` and 1 to
1,000 passes. Standard output contains one JSON record for opening the model,
then one per clip and pass. Pass 0 is the warm-up for that clip. Later passes
must match the warm-up's language, transcript, words and millisecond times.
Treat a nonzero exit as a failed comparison. No recognized text, filenames
or audio are written to the report.

`wallMs` and `cpuMs` measure the call to `zi_run`, including word alignment.
Process CPU time sums work across threads. Input reads and comparison of
results are outside both timers. For comparisons between builds, alternate
their order and compare medians for identical settings and inputs. Use the
app benchmarks to include JNI, worker startup or the voice activity detector.

## Updating the GNOME and Android apps

The two application repositories carry the same source revision as a
squashed Git subtree at `third_party/zirmeto-inference`. This keeps release
tarballs and offline builds self-contained. Make changes here first. From
a clean application checkout update the pin with

```sh
git subtree pull --prefix=third_party/zirmeto-inference ../zirmeto-inference main --squash
```

Rebuild both apps, run the CPU checks, and compare the same clips against
the previous version before shipping a new revision.

## Updating the Apple apps

The Apple apps verify and apply patches before compiling each runtime slice.
Export the same CMake rules, C sources and kernel checks used by Android to
that format. The exporter also refreshes the decoder and Metal patches. It preserves
other patches, including the apps' alignment patch. From this checkout run

```sh
python3 tools/export_apple.py ../cassini-mac ../cassini-ios
python3 tools/export_apple.py --check ../cassini-mac ../cassini-ios
```

The Apple builds check `hw.optional.arm.FEAT_DotProd` before using the
separate dot product object. A failed probe keeps the original code.
The specialized functions handle one row at a time, so ggml builds using
two-row I8MM kernels retain those kernels.

On Apple Silicon, set `SRC` to the freshly patched transcribe.cpp tree and
run the same synthetic CPU checks as Android. Use a separate test build
because it counts packed matrix calls. Release builds omit the counters.

```sh
cmake -S "$SRC" -B build/apple-check -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_OSX_ARCHITECTURES=arm64 -DGGML_NATIVE=OFF \
  -DTRANSCRIBE_BUILD_SHARED=OFF -DTRANSCRIBE_METAL=ON \
  -DTRANSCRIBE_USE_OPENMP=OFF -DGGML_METAL_EMBED_LIBRARY=ON -DZI_KERNEL_TESTS=ON
cmake --build build/apple-check --target check-cohere-kernels check-apple-metal --parallel 4
build/apple-check/check-cohere-kernels
build/apple-check/check-apple-metal
```

Benchmark CPU and Metal independently with the same warm-up and input order.
Compare language, transcript and timed words against the baseline for that
backend.

The embedded Metal build compiles 14 of ggml's 37 libraries up front,
including the dense matrix products used by Nano. The first request for a
missing function compiles the remaining libraries and the full matrix types
under the existing pipeline lock. The dispatch index then includes every
successfully compiled function. Neither the shader arithmetic nor the
precompiled metallib path changes. The Metal check requests a deferred
pipeline from two concurrent callers after the initial autorelease pool
drains, then checks that the original pipeline is still cached.

For Metal startup measurements, time model and session creation separately
from the first transcription. Metal caches shader compilations across processes.
Compare warm launches and fresh compilations separately. To exercise the
deferred path in a temporary build, add `GGML_METAL_LIB_SOFTMAX` to the deferred
set in `ggml-metal-device.m`. Confirm that exactly one deferred batch loads
and that the resulting timed words still match the standard Metal build.
