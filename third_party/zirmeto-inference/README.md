# zirmeto-inference

Shared C11 interface and CPU kernels for offline Cohere Transcribe 2 Nano
Q4_K_M on GNOME (Linux x86-64) and Android (arm64-v8a). The apps own downloads,
integrity checks, SpeechGate, recording, transcript layout and their respective
Python and JNI bindings. Both retain their sherpa-onnx engines for Parakeet.
The Mac and iOS apps share the CPU decoder and Arm kernels through their
pinned transcribe.cpp builds and keep their existing Metal integration.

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
for patch in transcribe-cpu-pool cpu x86_64; do
  patch --batch --fuzz=0 -p1 -d build/src < "patches/$patch.patch"
done
cmake -S . -B build/linux -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DZI_TRANSCRIBE_SOURCE="$PWD/build/src"
cmake --build build/linux --parallel 4
ctest --test-dir build/linux --output-on-failure
```

Linux stages the shared library and CPU modules together in `build/linux/lib`.
ggml scores modules at runtime, including a baseline without AVX. Android
uses `transcribe-cpu-pool.patch`, `cpu.patch` and `arm64.patch` with the NDK
toolchain, building a static
archive that links into the application's JNI library. Only the two specialized
quantized kernels and tiled multiplication compile with `+dotprod`. The process
checks HWCAP_ASIMDDP before entering them. A baseline NEON path remains
available. Neither platform requires GPU drivers.

The standalone `transcribe-cpu-pool.patch` reuses a ggml worker pool across
the graphs in one CPU decode and releases it on return. It is also suitable
for mixed Metal and CPU builds because it skips non-CPU backends. The
`cpu.patch` file exposes a fused first convolution through the active CPU
backend. AVX2 and NEON each reproduce the reduction order of
their own original kernel. Other CPU variants use ggml's normal convolution.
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
that format. The exporter also refreshes the decoder patch. It preserves
other patches, including the apps' alignment patch. From this checkout run

```sh
python3 tools/export_apple.py ../cassini-mac ../cassini-ios
python3 tools/export_apple.py --check ../cassini-mac ../cassini-ios
```

Arm dot-product instructions are confined to a separate object. Linux on
Android reports support through HWCAP, and the Apple builds check
`hw.optional.arm.FEAT_DotProd`. A failed probe keeps the original code.
The specialized functions handle one row at a time, so ggml builds using
two-row I8MM kernels retain those kernels.

On Apple Silicon, set `SRC` to the freshly patched transcribe.cpp tree and
run the same synthetic CPU checks as Android. Use a separate test build
because it counts packed matrix calls. Release builds omit the counters.

```sh
cmake -S "$SRC" -B build/apple-check -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_OSX_ARCHITECTURES=arm64 -DGGML_NATIVE=OFF \
  -DTRANSCRIBE_BUILD_SHARED=OFF -DTRANSCRIBE_METAL=ON \
  -DTRANSCRIBE_USE_OPENMP=OFF -DZI_KERNEL_TESTS=ON
cmake --build build/apple-check --target check-cohere-kernels --parallel 4
build/apple-check/check-cohere-kernels
```

Benchmark CPU and Metal independently with the same warm-up and input order.
Compare language, transcript and timed words against the baseline for that
backend. The CPU optimizations do not change the Metal kernels.
