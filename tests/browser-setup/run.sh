#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail
# E1: bound the run so a hang fails instead of living for days (exit 124/137).
limit=${CASSINI_RUN_TIMEOUT:-1200}
[[ $limit =~ ^0*[1-9][0-9]{0,8}$ ]] || { echo "CASSINI_RUN_TIMEOUT must be whole seconds, from 1 to 999999999" >&2; exit 2; }
package=$(realpath "$1")
output=$(realpath -m "$2")
source_root=$(cd "$(dirname "$0")/../.." && pwd)
node_binary=$(realpath "$(command -v node)")
mkdir -p "$output"
package_context=$(mktemp -d "$output/package-context-XXXXXXXX")
package_test_image="cassini-browser-package-test:$(sha256sum "$package" | cut -c1-12)"
cleanup() {
  rm -rf "$package_context"
  docker image rm "$package_test_image" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cp "$package" "$package_context/app.deb"
cp "$source_root/build-aux/ci/apt-install-bounded.sh" "$package_context/"
browser_binary=$(node -e 'console.log(require(process.argv[1]).chromium.executablePath())' "$source_root/tests/recording/node_modules/playwright")
browser_cache=$(dirname "$(dirname "$(dirname "$browser_binary")")")
test -x "$browser_binary"
"$source_root/tests/harness-image.sh" depends > "$package_context/depends"
# The harness stage (tests/harness-image.sh): built when its tag is new, or loaded from CI's cache.
# Its base is pinned to one digest (here, or for the whole job by CI's cache key)
# that both its tag and its build name.
export CASSINI_HARNESS_BASES
CASSINI_HARNESS_BASES=$("$source_root/tests/harness-image.sh" pin browser-setup)
base=$("$source_root/tests/harness-image.sh" base browser-setup)
harness=$("$source_root/tests/harness-image.sh" tag browser-setup)
if ! docker image inspect "$harness" >/dev/null 2>&1; then
  "$source_root/build-aux/ci/docker-build-bounded.sh" "browser-setup cached harness" docker build --pull --target harness --label cassini.scope=browser-startup-harness \
    --build-arg BASE="$base" \
    -f "$source_root/tests/browser-setup/Dockerfile" -t "$harness" "$package_context"
  "$source_root/tests/harness-image.sh" prune browser-setup
fi
"$source_root/build-aux/ci/docker-build-bounded.sh" "browser-setup current-archive refresh" docker build --no-cache --label cassini.scope=browser-startup-test --build-arg HARNESS="$harness" \
  --build-arg TEST_UID="$(id -u)" --build-arg TEST_GID="$(id -g)" \
  -f "$source_root/tests/browser-setup/Dockerfile" -t "$package_test_image" "$package_context"
# timeout must be the container's PID 1, so that its exit ends everything left in
# the container: refuse an ENTRYPOINT inherited from CASSINI_BROWSER_TEST_BASE
# through the harness image.
entrypoint=$(docker image inspect -f '{{json .Config.Entrypoint}}' "$package_test_image")
[ "$entrypoint" = null ] || { echo "$package_test_image has ENTRYPOINT $entrypoint: timeout must be PID 1" >&2; exit 2; }
docker run --rm --label cassini.scope=browser-startup-test --network=none --cap-drop=ALL \
  --security-opt=no-new-privileges --read-only --cpus=4 --memory=3g \
  --user "$(id -u):$(id -g)" --tmpfs /tmp:rw,exec,nosuid,nodev,size=512m --shm-size=128m \
  -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PLAYWRIGHT_BROWSERS_PATH=/browsers \
  -v "$source_root:/source:ro" -v "$output:/out:rw" -v "$browser_cache:/browsers:ro" \
  -v "$node_binary:/opt/node/bin/node:ro" -w /source "$package_test_image" \
  timeout --kill-after=30 "$limit" bash /source/tests/browser-setup/session.sh 2>&1 | tee "$output/session.log"
