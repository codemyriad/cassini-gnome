#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Network preparation has its own budget; never retry package configuration or tests.
#
#   apt-install-bounded.sh [--dist-upgrade] [APT_FLAG...] PACKAGE...
#
# Each attempt downloads everything first under a wall-clock bound (timeout(1):
# apt's own Acquire timeouts do not bound a mirror that keeps a connection
# trickling or keeps failing over between its addresses), falling back to the
# primary archive and then to mirrors.edge.kernel.org; only then does apt
# configure the packages, with --no-download and never again. A PACKAGE may be
# a local .deb path; apt resolves and downloads its dependencies the same way.
# --dist-upgrade first brings the system up to the current indexes (D68), with
# the same bounded download, before installing PACKAGE.
# CASSINI_APT_UPDATE_TIMEOUT and CASSINI_APT_DOWNLOAD_TIMEOUT (seconds, default
# 60 and 180) bound one attempt's index refresh and package download.
set -euo pipefail

upgrade=0
if [ "${1:-}" = --dist-upgrade ]; then
  upgrade=1
  shift
fi
has_pkg=0
local_deb=0
flags=()
for arg in "$@"; do
  case "$arg" in
    -*) flags+=("$arg") ;;
    */*.deb) has_pkg=1 local_deb=1 ;;
    *) has_pkg=1 ;;
  esac
done
[ "$has_pkg" -eq 1 ] || { echo "Usage: apt-install-bounded.sh [--dist-upgrade] [APT_FLAG...] PACKAGE..." >&2; exit 2; }
update_timeout=${CASSINI_APT_UPDATE_TIMEOUT:-60}
download_timeout=${CASSINI_APT_DOWNLOAD_TIMEOUT:-180}
for budget in "$update_timeout" "$download_timeout"; do
  [[ $budget =~ ^[1-9][0-9]{0,4}$ ]] || { echo "apt-install-bounded.sh: timeouts must be whole seconds, 1 to 99999" >&2; exit 2; }
done

export DEBIAN_FRONTEND=noninteractive

apt_root="${CASSINI_APT_SOURCES_DIR:-/etc/apt}"
mkdir -p "$apt_root/apt.conf.d"
conf_file="$apt_root/apt.conf.d/80cassini-network"
cat > "$conf_file" <<'EOF'
Acquire::Retries "5";
Acquire::Retries::Delay "true";
Acquire::Retries::Delay::Maximum "5";
Acquire::http::Timeout "15";
Acquire::https::Timeout "15";
APT::Update::Error-Mode "any";
EOF
chmod 0644 "$conf_file"

rewrite_ubuntu_mirrors() {
  local stage="$1"
  local certs_file="${CASSINI_SSL_CERTS_FILE:-/etc/ssl/certs/ca-certificates.crt}"
  local kernel_scheme="http"
  local label="primary Ubuntu archive"
  if [ "$stage" = "kernel" ]; then
    if [ -f "$certs_file" ]; then
      kernel_scheme="https"
      label="mirrors.edge.kernel.org HTTPS mirror"
    else
      kernel_scheme="http"
      label="mirrors.edge.kernel.org HTTP mirror (PGP-verified)"
    fi
  fi

  local -a candidates=()
  shopt -s nullglob
  candidates=(
    "$apt_root/sources.list"
    "$apt_root/sources.list.d/"*.list
    "$apt_root/sources.list.d/"*.sources
    "$apt_root/"apt-mirrors*.txt
  )
  shopt -u nullglob

  local src ref existing seen_path
  for src in "${candidates[@]}"; do
    [ -f "$src" ] || continue
    while IFS= read -r ref; do
      [ -n "$ref" ] || continue
      seen_path=0
      for existing in "${candidates[@]}"; do
        if [ "$existing" = "$ref" ]; then
          seen_path=1
          break
        fi
      done
      if [ "$seen_path" -eq 0 ]; then
        candidates+=("$ref")
      fi
    done < <(sed -nE 's/.*mirror\+file:([^[:space:]]+).*/\1/p' "$src")
  done

  local tmp_raw tmp_out path base line old_text new_text
  tmp_raw="$(mktemp)"
  tmp_out="$(mktemp)"

  for path in "${candidates[@]}"; do
    [ -f "$path" ] || continue
    if [ "$stage" = "primary" ]; then
      sed 's#://azure\.archive\.ubuntu\.com/ubuntu#://archive.ubuntu.com/ubuntu#g' "$path" > "$tmp_raw"
    else
      sed -E \
        -e "s#(https?|mirror)://((azure\\.)?archive|security)\\.ubuntu\\.com/ubuntu/?#${kernel_scheme}://mirrors.edge.kernel.org/ubuntu/#g" \
        -e "s#mirror://mirrors\\.ubuntu\\.com/mirrors\\.txt#${kernel_scheme}://mirrors.edge.kernel.org/ubuntu/#g" \
        "$path" > "$tmp_raw"
    fi

    base="${path##*/}"
    case "$base" in
      apt-mirrors*)
        : > "$tmp_out"
        while IFS= read -r line || [ -n "$line" ]; do
          if ! grep -Fqx -- "$line" "$tmp_out"; then
            printf '%s\n' "$line" >> "$tmp_out"
          fi
        done < "$tmp_raw"
        ;;
      *)
        cp "$tmp_raw" "$tmp_out"
        ;;
    esac

    old_text="$(cat "$path"; printf x)"
    new_text="$(cat "$tmp_out"; printf x)"
    if [ "$old_text" != "$new_text" ]; then
      cat "$tmp_out" > "$path"
      printf 'Network retry: %s in %s\n' "$label" "$path"
    fi
  done

  rm -f "$tmp_raw" "$tmp_out"
}

options=(-o Acquire::Retries=1 -o Acquire::http::Timeout=15 -o Acquire::https::Timeout=15 -o APT::Update::Error-Mode=any)
# One budget of 3 bounded attempts (and the mirror fallbacks between them) for
# every download below, so --dist-upgrade never multiplies the worst case.
attempt=1
fetch() {
  while :; do
    if timeout --kill-after=10 "$update_timeout" apt-get "${options[@]}" update &&
       timeout --kill-after=10 "$download_timeout" apt-get "${options[@]}" --download-only "$@"; then
      return 0
    fi
    if [ "$attempt" = 3 ]; then
      echo "Dependency network preparation failed after 3 bounded attempts; tests were not run." >&2
      exit 1
    fi
    attempt=$((attempt + 1))
    if [ "$attempt" = 2 ]; then
      echo "Dependency download failed or timed out; network retry 2/3, retaining cached files and replacing the Azure Ubuntu mirror with the primary archive." >&2
      rewrite_ubuntu_mirrors primary
    else
      echo "Dependency download failed or timed out; network retry 3/3, retaining cached files and replacing Ubuntu archive/security mirrors with mirrors.edge.kernel.org." >&2
      rewrite_ubuntu_mirrors kernel
    fi
  done
}
# No network and no retry after a fetch: package/configuration failures stay
# failures. The upgrade is configured before the install's packages are
# fetched: Docker's Ubuntu and Debian images empty the package cache after
# every dpkg run (/etc/apt/apt.conf.d/docker-clean).
if [ "$upgrade" = 1 ]; then
  fetch dist-upgrade -y ${flags[@]+"${flags[@]}"}
  apt-get --no-download dist-upgrade -y ${flags[@]+"${flags[@]}"}
fi
fetch install -y "$@"
if [ "$local_deb" = 1 ]; then
  # apt cannot take a local .deb with --no-download ("Pathname to install is
  # not absolute"): require the fetch to have left only file: URIs instead.
  remote=$(apt-get "${options[@]}" --print-uris -qq install -y "$@" | grep -v "^'file:" || true)
  if [ -n "$remote" ]; then
    printf 'apt-install-bounded.sh: still needs downloads after the bounded fetch:\n%s\n' "$remote" >&2
    exit 1
  fi
  exec apt-get install -y "$@"
fi
exec apt-get --no-download install -y "$@"
