#!/bin/sh
# shellcheck disable=SC2034 # $Z is used by the scripts that source this file
# Shared helpers for the container build scripts in build-aux/.
# Source it; do not run it:   . "$(dirname "$0")/../container.sh"
#
# Uses podman or docker, whichever is installed (podman first).
# Set CONTAINER_ENGINE=docker or CONTAINER_ENGINE=podman to choose.
# Sourced from the source root. Defines retry (build-aux/ci/retry.sh).

. build-aux/ci/retry.sh

if [ -z "${CONTAINER_ENGINE:-}" ]; then
  if command -v podman >/dev/null 2>&1; then
    CONTAINER_ENGINE=podman
  elif command -v docker >/dev/null 2>&1; then
    CONTAINER_ENGINE=docker
  else
    echo "error: neither podman nor docker is installed" >&2
    exit 1
  fi
fi

# Run a container. Rootless podman maps the caller's user into the container,
# so files written to bind mounts are already owned by the caller; with docker
# the scripts chown their output themselves.
container_run() {
  "$CONTAINER_ENGINE" run --rm --network host ${CASSINI_PERF_GATE:+-e CASSINI_PERF_GATE="$CASSINI_PERF_GATE"} "$@"
}

# Append to bind-mount options so SELinux hosts (Fedora, RHEL) let the
# container read them:   -v "$PWD":/in:ro$Z   -v "$PWD/dist":/out:rw$Z
Z=
if command -v selinuxenabled >/dev/null 2>&1 && selinuxenabled; then
  Z=,z
fi

container_build() {
  "$CONTAINER_ENGINE" build --network host "$@"
}

# Bases whose registry deletes a pinned digest within days (registry.opensuse.org keeps a Tumbleweed
# manifest for about a week), and our byte-for-byte copies of them: .github/workflows/ci-images.yml runs
# build-aux/ci/mirror-base.sh on every pinned digest of these (pin_images.MIRRORED_IMAGES), so the same
# digest stays pullable here after the upstream registry drops it. A digest names its bytes, so the copy is
# the pinned image itself, not a rebuild.
BASE_MIRROR=${CASSINI_BASE_MIRROR:-ghcr.io/codemyriad/cassini-gnome-ci}  # override only to test
BASE_MIRRORED="registry.opensuse.org/opensuse/tumbleweed:latest"

# The mirror's reference for a pinned digest of a mirrored base; fails for any other image.
base_mirror_ref() {
  case $1 in *@sha256:*) ;; *) return 1 ;; esac
  for base_mirrored in $BASE_MIRRORED; do
    if [ "${1%@sha256:*}" = "$base_mirrored" ]; then
      printf '%s@%s\n' "$BASE_MIRROR" "${1##*@}"
      return 0
    fi
  done
  return 1
}

# Pull IMAGE unless it is already local, as a run would, but retried:
# registries occasionally time out. Call it before running or building FROM it,
# and run or build FROM "$PULLED": IMAGE itself, or for a mirrored base whose
# registry no longer has the digest, the same digest from $BASE_MIRROR.
container_pull() {
  PULLED=$1
  "$CONTAINER_ENGINE" image inspect "$1" >/dev/null 2>&1 && return 0
  if pull_mirror=$(base_mirror_ref "$1"); then
    retry container_pull_either "$1" "$pull_mirror"
  else
    retry "$CONTAINER_ENGINE" pull -q "$1"
  fi
}

container_pull_either() {  # IMAGE MIRROR: pull IMAGE, else the same digest from MIRROR; sets PULLED
  PULLED=$1
  "$CONTAINER_ENGINE" pull -q "$1" && return 0
  PULLED=$2
  echo "::warning::$1 did not pull from its registry; using the same digest from $2" >&2
  "$CONTAINER_ENGINE" image inspect "$2" >/dev/null 2>&1 || "$CONTAINER_ENGINE" pull -q "$2"
}

# A tag-safe name for an image reference: fedora:44 -> fedora-44,
# fedora:44@sha256:... -> fedora-44.
image_slug() {
  case "$1" in
    *:*@sha256:*) printf '%s\n' "${1%@sha256:*}" | tr ':/@' '---' ;;
    *) printf '%s\n' "$1" | tr ':/@' '---' ;;
  esac
}

# Where one build attempt keeps its Meson test logs (testlog.txt, testlog.json,
# the pytest junit XML): a new directory NAME.1, NAME.2, ... under
# $CASSINI_TEST_LOGS, so a retried build keeps both attempts. Prints nothing
# when CASSINI_TEST_LOGS is unset (local builds keep no logs). The scripts
# mount it at /logs:   ${logs:+-v "$logs:/logs:rw$Z"}
test_log_dir() {
  [ -n "${CASSINI_TEST_LOGS:-}" ] || return 0
  log_n=1
  while [ -e "$CASSINI_TEST_LOGS/$1.$log_n" ]; do log_n=$((log_n + 1)); done
  mkdir -p "$CASSINI_TEST_LOGS/$1.$log_n"
  (cd "$CASSINI_TEST_LOGS/$1.$log_n" && pwd -P)
}

# One set of package-manager caches for one run of the calling build script, shared by its build container
# and its clean-install smoke container (GNOME-CI-CACHING.md item 3): the smoke install reuses the repository
# metadata (and, with dnf's keepcache, the packages) the build fetched minutes earlier instead of downloading
# them again. The smoke container still starts from the clean base image, so it still proves the runtime
# dependencies resolve. Named volumes (not bind mounts, whose root-owned files the caller could not delete),
# removed when the script exits; never shared between runs. Pass $PKG_CACHE_MOUNTS unquoted to each run.
#   pkg_cache_init   (sets PKG_CACHE_MOUNTS and an EXIT trap that removes the volumes)
pkg_cache_init() {
  pkg_cache_id=cassini-pkgcache-$$
  PKG_CACHE_MOUNTS="-v $pkg_cache_id-libdnf5:/var/cache/libdnf5 -v $pkg_cache_id-dnf:/var/cache/dnf -v $pkg_cache_id-zypp:/var/cache/zypp -v $pkg_cache_id-apt:/var/lib/apt/lists"
  trap pkg_cache_rm EXIT
}
pkg_cache_rm() {
  for pkg_cache_v in libdnf5 dnf zypp apt; do
    "$CONTAINER_ENGINE" volume rm -f "$pkg_cache_id-$pkg_cache_v" >/dev/null 2>&1 || true
  done
}

# Run a container with no network at all: only loopback.
container_run_offline() {
  "$CONTAINER_ENGINE" run --rm --network none "$@"
}

# The clean-install smoke test of a built package: run INSTALL (a sh script)
# in a fresh BASE container, with the network, to install the package and its
# dependencies; keep the result as a local image (cassini-pkgtest-installed:*,
# never pushed); then start that image with --network none and a read-only
# root, and smoke-test the installed app there, including writing the D11
# goldens down offline (build-aux/smoke-installed.py --whistle).
#   container_offline_smoke BASE INSTALL [run options for the install step...]
container_offline_smoke() {
  smoke_base=$1 smoke_install=$2
  smoke_cache=${CASSINI_PARAKEET_TEST_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/cassini/package-test-models}
  python3 tests/parakeet/prepare_model.py --cache "$smoke_cache"
  smoke_model=$smoke_cache/parakeet-ultra-0.6b-int8-v2/50c15b94ea9cb1c2f8dbcdcbc0f15b450169154deeb206923cb5388f60892366
  smoke_model=$(realpath "$smoke_model")
  shift 2
  smoke_name=cassini-pkgtest-install-$(image_slug "$smoke_base")-$$
  smoke_image=cassini-pkgtest-installed:$(image_slug "$smoke_base")-$$
  "$CONTAINER_ENGINE" rm -f "$smoke_name" >/dev/null 2>&1 || true
  if ! "$CONTAINER_ENGINE" run --name "$smoke_name" --network host "$@" "$smoke_base" sh -ec "$smoke_install"; then
    "$CONTAINER_ENGINE" rm -f "$smoke_name" >/dev/null 2>&1 || true
    return 1
  fi
  "$CONTAINER_ENGINE" commit "$smoke_name" "$smoke_image" >/dev/null
  "$CONTAINER_ENGINE" rm "$smoke_name" >/dev/null
  smoke_status=0
  container_run_offline --read-only --tmpfs /tmp:rw,exec,nosuid,nodev -e HOME=/tmp \
    -v "$PWD/build-aux:/aux:ro$Z" -v "$PWD/tests:/source/tests:ro$Z" -v "$smoke_model:/model:ro$Z" "$smoke_image" sh -ec '
      cassini-talk --help >/dev/null
      python3 -I /aux/smoke-installed.py --whistle /source/tests/whistle --parakeet /model --parakeet-tests /source/tests/parakeet
      echo "clean install smoke test passed, offline"
    ' || smoke_status=$?
  "$CONTAINER_ENGINE" rmi "$smoke_image" >/dev/null 2>&1 || true
  return $smoke_status
}
