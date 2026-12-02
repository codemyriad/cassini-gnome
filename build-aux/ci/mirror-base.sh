#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copy pinned base images, byte for byte, into the base mirror (container.sh's BASE_MIRROR), so a pinned
# digest stays pullable after its registry deletes it: registry.opensuse.org drops a Tumbleweed digest within
# days, which broke CI build images every 1-2 days (D-1234). container_pull falls back to the copy.
#
#   build-aux/ci/mirror-base.sh REF@sha256:DIGEST...     (main and schedule only: .github/workflows/ci-images.yml)
#
# Each REF must be a mirrored base (container.sh's BASE_MIRRORED, pin_images.MIRRORED_IMAGES) pinned to a
# single-platform manifest. The copy is tagged base-<slug>-<first 12 hex of the digest> (a tagged manifest
# is never garbage-collected) and must have exactly the pinned digest, or the run fails: it is the pinned
# image, not a rebuild. A digest already in the mirror is left alone; one the registry already dropped
# fails loudly, so a pin is mirrored by the next main push or nightly run, not discovered missing later.
set -eu
cd "$(dirname "$0")/../.."
. build-aux/container.sh
[ $# -gt 0 ] || { sed -n '7p' "$0" >&2; exit 2; }
status=0
for ref in "$@"; do
  if ! mirror=$(base_mirror_ref "$ref"); then
    echo "error: $ref is not a digest-pinned mirrored base ($BASE_MIRRORED)" >&2
    status=1
    continue
  fi
  digest=${ref##*@}
  dest="$BASE_MIRROR:base-$(image_slug "$ref")-$(printf '%s' "${digest#sha256:}" | cut -c1-12)"
  if docker buildx imagetools inspect --raw "$mirror" >/dev/null 2>&1; then
    echo "$ref: already mirrored as $mirror"
    continue
  fi
  # --prefer-index=false: copy the one manifest as it is instead of wrapping it in a new index.
  if ! retry docker buildx imagetools create --prefer-index=false -t "$dest" "$ref"; then
    echo "error: could not copy $ref (gone from its registry? then re-pin: pin_images.py --bump)" >&2
    status=1
    continue
  fi
  copied="sha256:$(docker buildx imagetools inspect --raw "$dest" | sha256sum | cut -d' ' -f1)"
  if [ "$copied" != "$digest" ]; then
    echo "error: $dest has digest $copied, not the pinned $digest" >&2
    status=1
    continue
  fi
  echo "mirrored $ref as $dest ($mirror)"
done
exit "$status"
