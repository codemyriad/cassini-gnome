#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Build handy-computer/transcribe.cpp v0.6.0 (fcdf11ce, MIT) + bundled ggml 1.1.0 (MIT)
# as a private CPU runtime for Cohere Transcribe 2 Nano Q4_K_M.
# The optional second argument is a pinned source tarball for offline builds.
set -euo pipefail

REPO_URL="${TRANSCRIBE_CPP_URL:-https://github.com/handy-computer/transcribe.cpp.git}"
PIN_COMMIT="${TRANSCRIBE_CPP_COMMIT:-fcdf11ce393741db1bf7a84c9d3b6d74c6684866}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="${1:-$ROOT/transcribe/bundle}"
if [[ -n ${TRANSCRIBE_BUILD_DIR:-} ]]; then
  mkdir -p "$TRANSCRIBE_BUILD_DIR"
fi
WORK_DIR=$(mktemp -d "${TRANSCRIBE_BUILD_DIR:-${TMPDIR:-/tmp}}/transcribe-cpp-build.XXXXXX")
CLEAN_WORK="${TRANSCRIBE_KEEP_BUILD:-0}"
if [[ "$CLEAN_WORK" == 1 ]]; then
  echo "Retaining the patched source at $WORK_DIR/src"
fi

cleanup() {
  if [ "$CLEAN_WORK" != "1" ] && [ -d "$WORK_DIR" ]; then
    rm -rf "$WORK_DIR"
  fi
}
trap cleanup EXIT

echo "Building transcribe.cpp @ ${PIN_COMMIT} into ${OUT_DIR}"
if [[ -n ${2:-} ]]; then
  "$ROOT/build-aux/transcribe-cache.sh" --verify "$2"
  mkdir "$WORK_DIR/src"
  tar -xzf "$2" --strip-components=1 -C "$WORK_DIR/src"
else
  git clone --filter=blob:none --no-checkout "$REPO_URL" "$WORK_DIR/src"
  git -C "$WORK_DIR/src" checkout "$PIN_COMMIT"
fi
INFERENCE="$ROOT/third_party/zirmeto-inference"
for file in "$ROOT/build-aux/transcribe-auto-cjk.patch" \
            "$INFERENCE"/patches/{transcribe-cpu-pool,cpu-encoder-cancel,cpu,x86_64}.patch; do
  patch --batch --fuzz=0 -p1 -d "$WORK_DIR/src" < "$file"
done

cmake -S "$INFERENCE" -B "$WORK_DIR/build" -G Ninja \
  -DZI_TRANSCRIBE_SOURCE="$WORK_DIR/src" \
  -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF \
  -DCMAKE_SHARED_LINKER_FLAGS="${LDFLAGS:-} -Wl,--strip-all" \
  -DCMAKE_MODULE_LINKER_FLAGS="${LDFLAGS:-} -Wl,--strip-all"

cmake --build "$WORK_DIR/build" --parallel "${CMAKE_BUILD_PARALLEL_LEVEL:-4}"

mkdir -p "$OUT_DIR"
install -m 755 "$WORK_DIR/build/lib"/{libzirmeto_inference.so,libtranscribe.so,libggml.so.1,libggml-base.so.1,libggml-cpu-*.so} "$OUT_DIR/"
install -m 644 "$WORK_DIR/src/LICENSE" "$OUT_DIR/LICENSE.transcribe.cpp"
install -m 644 "$WORK_DIR/src/ggml/LICENSE" "$OUT_DIR/LICENSE.ggml"
