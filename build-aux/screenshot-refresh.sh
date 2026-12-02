#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# D-1138/D-1242: regenerate the screenshots committed in docs/screenshots, in place. The nightly
# .github/workflows/screenshot-refresh.yml (vendored from cassini-ux, see .github/screenshot-refresh/)
# runs this on ubuntu-24.04 when a UI-facing commit landed since the last refresh, then opens a PR with
# whatever changed.
#
#   build-aux/screenshot-refresh.sh              render in a pinned Ubuntu 26.04 container (docker or
#                                                podman, as the CI UX boards on ubuntu-26.04), then update
#   build-aux/screenshot-refresh.sh --render OUT render the boards into OUT with this machine's toolchain
#                                                (what the container runs; needs the ux-shot.yml packages)
#   build-aux/screenshot-refresh.sh --from DIR   update docs/screenshots from boards already rendered in
#                                                DIR, such as the ux-boards artifact of a CI run on main
#
# Every README image is a copy of one UX board (docs/README.md "Screenshots"). Images no board makes any
# more are deleted. docs/screenshots/interjections/ is a before/after record against a fixed baseline
# commit (docs/transcript-quotes.md), not the current UI, so it is left as it is. Any failure exits
# non-zero before docs/screenshots is touched.
set -euo pipefail
cd "$(dirname "$(realpath "$0")")/.."

SHOTS_DIR=docs/screenshots
# README image:board it copies.
SHOTS=(
  library.png:library.png
  first-run.png:first-run.png
  record-first.png:record-first.png
  recording.png:recording.png
  meeting.png:meeting.png
  speakers.png:speakers.png
  saved-voices.png:saved-voices.png
  search.png:search.png
  received.png:received.png
  export.png:export.png
  settings.png:settings-transcription.png
  what-is-recorded.png:what-is-recorded-browser.png
  companion-setup.png:companion-setup-connected.png
)
# Folders under docs/screenshots that are not renders of the current UI.
FROZEN=(interjections)
# The ux-shot.yml packages (same pinned fonts), plus what the runner image has and a bare one lacks
# (install-deps.sh). Installed with recommends, as ux-shot.yml does.
PACKAGES=(gcc libc6-dev openbox x11-utils python3-gi python3-numpy gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gstreamer-1.0
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good meson ninja-build gettext
  libglib2.0-dev-bin libgtk-4-bin desktop-file-utils appstream xvfb xauth xdotool dbus-x11
  locales fontconfig python3-pil python3-pytest at-spi2-core gir1.2-atspi-2.0 libzstd1 fonts-cantarell=0.303.1-4 fonts-inter=4.1+ds-1
  ca-certificates git libglib2.0-bin python3-jsonschema python3-rfc3339-validator)
IMAGE=ubuntu:26.04@sha256:065aa8626841f16057b78b027b464cd59c4fac36c204c72dcbf48d66f5fa8a96
# The container's wall-clock budget in seconds (the workflow gives the job 60 minutes).
limit=${CASSINI_RUN_TIMEOUT:-3000}
[[ $limit =~ ^0*[1-9][0-9]{0,8}$ ]] || { echo "CASSINI_RUN_TIMEOUT must be whole seconds, from 1 to 999999999" >&2; exit 2; }

is_png() { [ -f "$1" ] && [ ! -L "$1" ] && [ "$(head -c 8 "$1" | od -An -tx1 | tr -d ' \n')" = 89504e470d0a1a0a ]; }

# Copy the boards in $1 over docs/screenshots and delete the screenshots nothing makes any more.
update_from() {
  local from=$1 pair image board stale keep
  for pair in "${SHOTS[@]}"; do
    board=${pair#*:}
    is_png "$from/$board" || { echo "error: $from/$board is missing or not a PNG" >&2; return 1; }
  done
  mkdir -p "$SHOTS_DIR"
  for pair in "${SHOTS[@]}"; do
    image=${pair%%:*} board=${pair#*:}
    cp "$from/$board" "$SHOTS_DIR/$image.tmp"
    mv -f "$SHOTS_DIR/$image.tmp" "$SHOTS_DIR/$image"
  done
  while IFS= read -r -d '' stale; do
    keep=0
    for pair in "${SHOTS[@]}"; do [ "$stale" != "$SHOTS_DIR/${pair%%:*}" ] || keep=1; done
    for image in "${FROZEN[@]}"; do
      case "$stale" in "$SHOTS_DIR/$image"/*) keep=1 ;; esac
    done
    if [ "$keep" = 0 ]; then
      echo "removing obsolete $stale"
      rm -f "$stale"
    fi
  done < <(find "$SHOTS_DIR" -type f -name '*.png' -print0)
  echo "updated ${#SHOTS[@]} screenshots in $SHOTS_DIR from $from"
}

# Build and install the development profile (with Whistle and sherpa, as the CI boards) into a temporary
# prefix, then render the boards the README uses into $1.
render() {
  local out work
  out=$(realpath -m "$1")
  work=$(mktemp -d /tmp/cassini-screenshot-refresh-XXXXXXXX)
  # shellcheck disable=SC2064 # expand $work now
  trap "rm -rf '$work'" EXIT
  mkdir -p "$out"
  CASSINI_WHISTLE_CACHE="$work/whistle-cache" build-aux/whistle-cache.sh
  CASSINI_SHERPA_CACHE="$work/sherpa-cache" build-aux/sherpa-cache.sh
  meson setup "$work/build" --prefix="$work/install" -Dprofile=development \
    -Dwhistle=enabled -Dwhistle_cache="$work/whistle-cache" -Dsherpa=enabled -Dsherpa_cache="$work/sherpa-cache"
  meson install -C "$work/build"
  build-aux/ux-boards.sh "$work/install/bin/cassini-talk" "$out"
  CASSINI_TEST_BUILD="$work/build" build-aux/ux-screenshot.sh tests/ui/what-is-recorded.py "$out/what-is-recorded.png"
  CASSINI_TEST_BUILD="$work/build" build-aux/ux-screenshot.sh tests/ui/companion.py "$out/companion-setup.png"
}

# Render in a fresh pinned Ubuntu 26.04 container from a copy of this tree, then update docs/screenshots.
render_in_container() {
  local out
  # shellcheck source=build-aux/container.sh
  . build-aux/container.sh
  out=$(mktemp -d /tmp/cassini-screenshot-refresh-out-XXXXXXXX)
  # shellcheck disable=SC2064 # expand $out now
  trap "rm -rf '$out' 2>/dev/null || true" EXIT
  # E1: timeout is the container's PID 1, so a hung render dies with everything it started, even when
  # nothing outside (the workflow's own budget) stops the docker client.
  container_pull "$IMAGE"
  # shellcheck disable=SC2016 # the script runs in the container
  container_run -v "$PWD:/src:ro$Z" -v "$out:/out:rw$Z" -e DEBIAN_FRONTEND=noninteractive "$PULLED" \
    timeout --kill-after=30 "$limit" bash -ec '
    trap "chown -R \"\$(stat -c %u:%g /out)\" /out" EXIT
    bash /src/build-aux/ci/apt-install-bounded.sh -qq "$@" >/dev/null
    locale-gen en_GB.UTF-8 en_US.UTF-8 >/dev/null
    mkdir /build
    tar -C /src -cf - --exclude=./.git --exclude=./.venv --exclude="./_build*" --exclude="./_install*" \
      --exclude=./.whistle-cache --exclude=./.sherpa-cache --exclude=./dist --exclude=./tests/recording/node_modules \
      --exclude=__pycache__ . | tar -C /build -xf -
    cd /build
    build-aux/screenshot-refresh.sh --render /out
  ' sh "${PACKAGES[@]}"
  update_from "$out"
}

case "$#:${1:-}" in
  0:) render_in_container ;;
  2:--render) render "$2" ;;
  2:--from) update_from "$2" ;;
  *) echo "usage: $0 [--render OUT | --from DIR]" >&2; exit 2 ;;
esac
