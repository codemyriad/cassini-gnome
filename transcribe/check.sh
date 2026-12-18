#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail
unset GGML_BACKEND_PATH LD_LIBRARY_PATH
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
"$here/../build-aux/transcribe-cache.sh" --verify "$1"
tar -xzf "$1" --strip-components=3 -C "$tmp" --wildcards '*/ggml/include/*.h'
inference="$here/../third_party/zirmeto-inference"
cc -std=c11 -I"$inference" "$inference/smoke.c" -L"$2" -Wl,-rpath,"$2" -lzirmeto_inference -o "$tmp/smoke"
"$tmp/smoke"
c++ -std=c++17 -O2 -I"$tmp" "$inference/tests/x86_64.cpp" -L"$2" -Wl,-rpath,"$2" \
    -l:libggml.so.1 -l:libggml-base.so.1 -ldl -o "$tmp/check"
"$tmp/check" "$2/libtranscribe.so"
# An older x86-64 CPU must still work when no AVX module can be used.
cp "$2"/{libggml.so.1,libggml-base.so.1,libggml-cpu-x64.so,libtranscribe.so} "$tmp/"
LD_LIBRARY_PATH="$tmp" "$tmp/check" "$tmp/libtranscribe.so"
