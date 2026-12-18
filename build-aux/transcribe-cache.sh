#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# The source archive includes ggml. No model weights enter the build.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cache=${ZIRMETO_TRANSCRIBE_CACHE:-"$root/.transcribe-cache"}
commit=fcdf11ce393741db1bf7a84c9d3b6d74c6684866
digest=2549f11a50447b95db742844b0c1f7c9eb4a9fa9408aa23ff800e34aa7a1a8a2

verify() {
  printf '%s  %s\n' "$digest" "$1" | sha256sum --check
}

if [[ ${1:-} == --verify ]]; then
  verify "$2"
  exit
fi
mkdir -p "$cache"
archive="$cache/transcribe.cpp.tar.gz"
if [[ ! -f $archive ]]; then
  tmp=$(mktemp "$cache/download.XXXXXX")
  trap 'rm -f "$tmp"' EXIT
  curl -fLSs --retry 3 "https://github.com/handy-computer/transcribe.cpp/archive/$commit.tar.gz" -o "$tmp"
  verify "$tmp"
  mv "$tmp" "$archive"
fi
verify "$archive"
