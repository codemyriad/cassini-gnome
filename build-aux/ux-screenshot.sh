#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Usage: ux-screenshot.sh INSTALLED_APP OUTPUT.png
set -euo pipefail
# E1: bound the run so a hang fails instead of living for days (exit 124/137).
limit=${ZIRMETO_RUN_TIMEOUT:-300}
[[ $limit =~ ^0*[1-9][0-9]{0,8}$ ]] || { echo "ZIRMETO_RUN_TIMEOUT must be whole seconds, from 1 to 999999999" >&2; exit 2; }
bounded=$(dirname "$(realpath "$0")")/bounded-run.sh
[ "$#" -eq 2 ] || { echo "Usage: $0 installed-app output.png" >&2; exit 1; }
app=$(realpath "$1")
output=$(realpath -m "$2")
runtime=$(mktemp -d /tmp/zirmeto-ux-shot-XXXXXXXX)
cleanup() {
  local result=$?
  # Portals activated on the private bus can outlive the app briefly. Detach
  # only mounts under this run's mktemp directory before removing it.
  local helper
  helper=$(command -v fusermount3 || command -v fusermount || true)
  if [ -n "$helper" ]; then
    "$helper" -uz "$runtime/run/doc" >/dev/null 2>&1 || true
    "$helper" -uz "$runtime/run/gvfs" >/dev/null 2>&1 || true
  fi
  rm -rf "$runtime"
  return "$result"
}
trap cleanup EXIT
mkdir -m 700 "$runtime/run" "$runtime/home"
export HOME="$runtime/home" XDG_RUNTIME_DIR="$runtime/run"
# Give the isolated Library fixture its normal user-facing caption on the hero.
case ${ZIRMETO_SCREENSHOT_BOARD:-} in
  first-run|record-first)
    if [ -n "${ZIRMETO_LIBRARY_DIR:-}" ]; then
      mkdir -p "$HOME/Music"
      ln -s "$(realpath "$ZIRMETO_LIBRARY_DIR")" "$HOME/Music/Zirmeto"
      export ZIRMETO_LIBRARY_DIR="$HOME/Music/Zirmeto"
    fi
    ;;
esac
export XDG_CONFIG_HOME="$runtime/config" XDG_CACHE_HOME="$runtime/cache" XDG_DATA_HOME="$runtime/data"
export GSK_RENDERER=cairo GDK_BACKEND=x11 GSETTINGS_BACKEND=memory
export ADW_DISABLE_PORTAL=1
export GIO_USE_VFS=local GTK_USE_PORTAL=0
export TZ=Europe/Rome LANG=en_GB.UTF-8 LC_ALL=en_GB.UTF-8
export LANGUAGE="${ZIRMETO_SCREENSHOT_LANGUAGE:-en_GB}"
export PULSE_SERVER="unix:$runtime/no-audio.sock" PIPEWIRE_REMOTE=zirmeto-ux-no-audio
fonts=${ZIRMETO_SCREENSHOT_FONT_DIR:-/usr/share/fonts/opentype}
[ -f "$fonts/cantarell/Cantarell-VF.otf" ] || { echo "Install pinned Cantarell or set ZIRMETO_SCREENSHOT_FONT_DIR" >&2; exit 1; }
python3 - "$runtime/fonts.conf" "$fonts" "$runtime/font-cache" <<'PYFONT'
import html,sys
from pathlib import Path
output,root,cache=map(Path,sys.argv[1:])
output.write_text('<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd"><fontconfig>'
  + ''.join('<dir>'+html.escape(str(root/name))+'</dir>' for name in ['cantarell','inter'] if (root/name).is_dir())
  + '<cachedir>'+html.escape(str(cache))+'</cachedir>'
  + '<alias><family>sans-serif</family><prefer><family>Cantarell</family></prefer></alias></fontconfig>')
PYFONT
export FONTCONFIG_FILE="$runtime/fonts.conf"
fc-match -f '%{family}: %{file}\n' Cantarell
export ZIRMETO_SCREENSHOT_ISOLATED=1 ZIRMETO_SCREENSHOT_OUT="$output"
unset WAYLAND_DISPLAY WAYLAND_SOCKET DISPLAY DBUS_SESSION_BUS_ADDRESS ADW_DEBUG_ACCENT_COLOR
scale=${ZIRMETO_SCREENSHOT_SCALE:-1}
case "$scale" in
  1) screen=1280x900x24 ;;
  2) screen=2560x1800x24 ;;
  *) echo "Screenshot scale must be 1 or 2" >&2; exit 1 ;;
esac
export GDK_SCALE="$scale"
exec_args=("$app")
# parallel-jobs.py gives each worker its own display range: -n after -a starts
# there, and -a still moves on to the next display if that one is taken.
xvfb_from=()
if [ -n "${ZIRMETO_XVFB_SERVERNUM:-}" ]; then
  [[ $ZIRMETO_XVFB_SERVERNUM =~ ^[1-9][0-9]{0,4}$ ]] || { echo "ZIRMETO_XVFB_SERVERNUM must be a display number" >&2; exit 2; }
  xvfb_from=(-n "$ZIRMETO_XVFB_SERVERNUM")
fi
"$bounded" "$limit" dbus-run-session -- xvfb-run -a "${xvfb_from[@]}" -s "-screen 0 $screen -nolisten tcp" "${exec_args[@]}"
