#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Build handy-computer/transcribe.cpp v0.6.0 (fcdf11ce, MIT) + bundled ggml 1.1.0 (MIT)
# as a portable shared library for Cohere Transcribe 2 Nano Q4_K_M POC (D-1287/D-1288).
set -euo pipefail

REPO_URL="${TRANSCRIBE_CPP_URL:-https://github.com/handy-computer/transcribe.cpp.git}"
PIN_COMMIT="${TRANSCRIBE_CPP_COMMIT:-fcdf11ce393741db1bf7a84c9d3b6d74c6684866}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="${1:-$ROOT/transcribe/bundle}"
WORK_DIR="${TRANSCRIBE_BUILD_DIR:-$(mktemp -d "${TMPDIR:-/tmp}/transcribe-cpp-build.XXXXXX")}"
CLEAN_WORK="${TRANSCRIBE_KEEP_BUILD:-0}"

cleanup() {
  if [ "$CLEAN_WORK" != "1" ] && [ -d "$WORK_DIR" ]; then
    rm -rf "$WORK_DIR"
  fi
}
trap cleanup EXIT

echo "Building transcribe.cpp @ ${PIN_COMMIT} into ${OUT_DIR}"
git clone --filter=blob:none --no-checkout "$REPO_URL" "$WORK_DIR/src"
git -C "$WORK_DIR/src" checkout "$PIN_COMMIT"
git -C "$WORK_DIR/src" apply "$ROOT/build-aux/transcribe-auto-cjk.patch"

cmake -S "$WORK_DIR/src" -B "$WORK_DIR/build" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DTRANSCRIBE_BUILD_SHARED=ON \
  -DGGML_NATIVE=OFF \
  -DTRANSCRIBE_USE_OPENMP=OFF \
  -DTRANSCRIBE_BUILD_TESTS=OFF \
  -DTRANSCRIBE_BUILD_EXAMPLES=OFF \
  -DTRANSCRIBE_BUILD_TOOLS=OFF

cmake --build "$WORK_DIR/build" --target transcribe -j"$(nproc)"

mkdir -p "$OUT_DIR"
find "$WORK_DIR/build" -maxdepth 4 \( -type f -o -type l \) \( -name 'libtranscribe.so*' -o -name 'libggml*.so*' \) -exec cp -a {} "$OUT_DIR/" \;

if [ ! -e "$OUT_DIR/libtranscribe.so" ]; then
  echo "ERROR: libtranscribe.so was not produced in $OUT_DIR" >&2
  exit 1
fi
ls -la "$OUT_DIR"
