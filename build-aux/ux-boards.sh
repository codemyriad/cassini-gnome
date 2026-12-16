#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Render production Library widgets against the shared, generated read-only fixtures.
set -euo pipefail
app=$(realpath "$1")
out=$(realpath -m "$2")
fixture=$(mktemp -d /tmp/zirmeto-library-boards-XXXXXXXX)
trap 'rm -rf "$fixture"' EXIT
python3 ux/library-vectors/make.py "$fixture"
python3 tests/ui/recording-fixture.py "$fixture"
mkdir -p "$out"
for board in library first-run meeting record-first recording received export search settings-recording settings-transcription settings-library settings-companion speakers saved-voices saved-voices-empty voices-question shortcuts; do
  case_name=main
  [ "$board" != first-run ] || case_name=empty
  [ "$board" != record-first ] || case_name=first-record
  [ "$board" != recording ] || case_name=recording
  [ "$board" != received ] || case_name=received-only
  ZIRMETO_LIBRARY_DIR="$fixture/$case_name/root" \
  ZIRMETO_SCREENSHOT_ACTIVITY="$fixture/$case_name/activity.json" \
  ZIRMETO_SCREENSHOT_NOW=1793107080000 ZIRMETO_SCREENSHOT_BOARD="$board" \
    build-aux/ux-screenshot.sh "$app" "$out/$board.png"
done
