#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail
src=$1
cmake -S "$src" -B "$src/build" -G Ninja -DGGML_NATIVE=OFF -DTRANSCRIBE_BUILD_TESTS=OFF -DTRANSCRIBE_BUILD_EXAMPLES=OFF
cmake --build "$src/build" --target ggml-base -j4
c++ -std=c++17 -I"$src/src" -I"$src/include" -I"$src/ggml/include" \
  tests/cohere_auto_cjk.cpp "$src/src/arch/cohere_v2/text.cpp" \
  "$src/build/ggml/src/libggml-base.a" -pthread -ldl -o "$src/check-auto"
"$src/check-auto"
