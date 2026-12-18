#!/bin/sh
# Build the RPM in a container and copy it (and the SRPM) to ./dist.
#   build-aux/rpm/build.sh [--nocheck] [base-image]      (default: fedora:44)
# fedora:44 (Python 3.14) until onnxruntime has cp315 wheels for the pinned ORT;
# fedora:latest is Python 3.15. Move back with the CI matrix (packages.yml).
# Works with Fedora (dnf) and openSUSE (zypper) images, e.g.
#   build-aux/rpm/build.sh registry.opensuse.org/opensuse/tumbleweed:latest
set -eu
cd "$(dirname "$0")/../.."
. build-aux/container.sh
NOCHECK=0
if [ "${1:-}" = "--nocheck" ]; then
  NOCHECK=1
  shift
fi
case "$#:${1:-}" in
  0:|1:[!-]*) ;;
  *) echo "usage: $0 [--nocheck] [base-image]" >&2; exit 2 ;;
esac
BASE=${1:-fedora:44@sha256:15da97ed9aa94dd3d92c3925eb89520f6c80e07ea7ee24cba848d1f8b6912b3e}
VERSION=$(sed -n "s/^ *version: *'\([^']*\)'.*/\1/p" meson.build | head -n1)
SPEC_VERSION=$(sed -n 's/^Version: *//p' build-aux/rpm/zirmeto.spec)
if [ "$VERSION" != "$SPEC_VERSION" ]; then
  echo "error: meson.build says $VERSION but the spec says $SPEC_VERSION" >&2
  exit 1
fi
# The pinned writing-down artifacts, the spec's Source1-5. rpmbuild itself
# never downloads them.
build-aux/whistle-cache.sh
build-aux/sherpa-cache.sh
build-aux/transcribe-cache.sh
mkdir -p dist
# Per base image, so parallel builds (make -j packages) do not swap names.
name_file=.rpm-name-$(image_slug "$BASE")
logs=$(test_log_dir "rpm-$(image_slug "$BASE")")
container_pull "$BASE"
base_image=$PULLED  # $BASE, or the same digest from the base mirror (container.sh)
pkg_cache_init
# The build container: a prebuilt image with the BuildRequires already installed (build-aux/ci/ci-image.sh,
# GHCR) when one exists for these exact inputs, else the base. The clean-install step below always uses the base.
build_image=$(build-aux/ci/ci-image.sh use rpm "$BASE")
[ "$build_image" != "$BASE" ] || build_image=$base_image
# Only the package installs reach the network; each is retried (retry.sh).
# shellcheck disable=SC2086 # PKG_CACHE_MOUNTS is a list of run options
container_run $PKG_CACHE_MOUNTS -e VERSION="$VERSION" -e NAME_FILE="$name_file" -e NOCHECK="$NOCHECK" -v "$PWD":/in:ro$Z -v "$PWD/dist":/out:rw$Z ${logs:+-v "$logs:/logs:rw$Z"} "$build_image" sh -ec '
  . /in/build-aux/ci/retry.sh
  top=/build/rpmbuild src=/build/zirmeto-$VERSION
  # Keep the Meson test logs (test_log_dir). After a successful build rpm
  # >= 4.20 removes the build directory, so %check copies them itself
  # (zirmeto_test_logs); this covers a failed %check.
  save_logs() {
    [ -d /logs ] || return 0
    find $top/BUILD -type d -name meson-logs -exec cp -a {}/. /logs/ \;
    cp /etc/os-release /logs/os-release  # G11: the image that ran the tests
    chown -R "$(stat -c %u:%g /logs)" /logs
  }
  trap "save_logs || true" EXIT
  set --
  [ ! -d /logs ] || set -- --define "zirmeto_test_logs /logs"
  [ "$NOCHECK" != 1 ] || set -- "$@" --nocheck
  mkdir -p $top/SOURCES $top/SPECS "$src"
  spec=$top/SPECS/zirmeto.spec
  install -m 644 /in/build-aux/rpm/zirmeto.spec "$spec"
  if command -v dnf >/dev/null 2>&1; then
    # The minimal Fedora image otherwise installs only en_US translations.
    mkdir -p /etc/rpm
    printf "%%_install_langs en:it:fr:es:pt_BR:pt_PT\n" > /etc/rpm/macros.zz-zirmeto-languages
    # Keep downloaded packages in the shared cache for the clean-install step (pkg_cache_init).
    printf "keepcache=True\n" >> /etc/dnf/dnf.conf
  fi
  if [ -f /etc/zirmeto-rpm-deps-installed ]; then
    echo "BuildRequires preinstalled in this image (build-aux/ci/ci-image.sh)"
  elif command -v dnf >/dev/null 2>&1; then
    retry dnf -y install rpm-build tar xz "dnf-command(builddep)"
    retry dnf -y --setopt=install_weak_deps=False builddep "$spec"
    retry dnf -y install rpmlint || true
  elif command -v zypper >/dev/null 2>&1; then
    retry sh /in/build-aux/ci/prepare_tumbleweed.sh
    retry zypper -n install rpm-build tar xz
    requires=$(rpmspec -q --buildrequires "$spec" | tr -d " ")
    # Word splitting is wanted: one argument per BuildRequires.
    retry zypper -n install $requires
    retry zypper -n install rpmlint || true
  else
    echo "error: no dnf or zypper in this image" >&2; exit 1
  fi

  # Source1-5, named after their pinned URLs, from .whistle-cache: every
  # ONNX Runtime wheel, of which the spec takes the one for its Python.
  python3 -c "
import json, shutil
pins = json.load(open(\"/in/whistle/pins.json\"))
for name, info in pins[\"artifacts\"].items():
    shutil.copyfile(\"/in/.whistle-cache/\" + name, \"$top/SOURCES/\" + info[\"url\"].rsplit(\"/\", 1)[1])
for info in pins[\"onnxruntime\"][\"wheels\"].values():
    name = info[\"url\"].rsplit(\"/\", 1)[1]
    shutil.copyfile(\"/in/.whistle-cache/\" + name, \"$top/SOURCES/\" + name)
"
  install -m 644 /in/.sherpa-cache/* /in/.transcribe-cache/transcribe.cpp.tar.gz "$top/SOURCES/"
  cp -a /in/. "$src"
  cd "$src"
  rm -rf .whistle-cache .sherpa-cache .transcribe-cache .git _build* _install _flatpak build builddir dist repo .flatpak-builder .venv obj-* \
    .pytest_cache .ruff_cache transcribe/bundle debian/.debhelper debian/zirmeto debian/tmp \
    tests/recording/node_modules tests/recording/artifacts *.flatpak
  find . -name __pycache__ -prune -exec rm -rf {} +
  cd /build
  tar -cJf $top/SOURCES/zirmeto-$VERSION.tar.xz zirmeto-$VERSION

  # openSUSE defines no %{dist}; tag its RPMs with the distro so they do not
  # clash in dist/ with builds for other distros.
  dist=$(rpm --eval "%{?dist}")
  if [ -z "$dist" ]; then
    dist=.$(. /etc/os-release; echo "$ID${VERSION_ID:+.$VERSION_ID}" | tr -- "-" "_")
    case $dist in .opensuse_tumbleweed*) dist=.opensuse_tumbleweed ;; esac
  fi
  rpmbuild -ba --define "_topdir $top" --define "dist $dist" "$@" "$spec"
  if command -v rpmlint >/dev/null 2>&1; then
    rpmlint -r /in/build-aux/rpm/zirmeto-rpmlintrc $top/RPMS/x86_64/*.rpm $top/SRPMS/*.rpm || true
  fi

  ZIRMETO_TEST_PACKAGE_MIGRATION=1 python3 -I /in/build-aux/ci/package_migration.py rpm $top/RPMS/x86_64/*.rpm
  test -x /usr/bin/zirmeto
  head -n1 /usr/bin/zirmeto | grep -qx "#!/usr/bin/python3"
  python3 -I /in/build-aux/smoke-installed.py
  python3 -I /in/build-aux/ci/validate_installed.py "$VERSION"

  cp $top/RPMS/x86_64/*.rpm $top/SRPMS/*.rpm /out/
  chown "$(stat -c %u:%g /out)" /out/*.rpm 2>/dev/null || true
  # Tell the clean-install step below which file this build produced.
  basename $top/RPMS/x86_64/*.rpm > "/out/$NAME_FILE"
'
rpm_name=$(cat "dist/$name_file") && rm -f "dist/$name_file"

# The build container has every BuildRequires installed, which can hide a
# missing Requires; install the package in a fresh container, then check it
# there with no network, writing the D11 goldens down offline.
# shellcheck disable=SC2086 # PKG_CACHE_MOUNTS is a list of run options
container_offline_smoke "$base_image" '
  . /ci/retry.sh
  if command -v dnf >/dev/null 2>&1; then
    mkdir -p /etc/rpm
    printf "%%_install_langs en:it:fr:es:pt_BR:pt_PT\n" > /etc/rpm/macros.zz-zirmeto-languages
    # Without weak deps: this checks that Requires alone are enough.
    retry dnf -y -q --setopt=install_weak_deps=False install "/d/$RPM"
    dnf clean all >/dev/null
  else
    retry sh /ci/prepare_tumbleweed.sh
    retry zypper -n -q install --allow-unsigned-rpm "/d/$RPM"
    zypper -n clean -a >/dev/null
  fi
' $PKG_CACHE_MOUNTS -v "$PWD/dist":/d:ro$Z -v "$PWD/build-aux/ci":/ci:ro$Z -e RPM="$rpm_name"
ls -l dist/*.rpm
