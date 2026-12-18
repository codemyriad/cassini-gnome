# RPM spec for Fedora and openSUSE. Build it with build-aux/rpm/build.sh,
# which makes the source tarball from the working tree and puts Source1-5
# (from .whistle-cache) next to it.
Name:           zirmeto
Version:        0.4.4
Release:        1%{?dist}
# The package rename must remove the legacy files through the package manager.
Obsoletes:      cassini-viewer < 0.4.0
Obsoletes:      cassini-talk < 1:0
Provides:       cassini-talk = %{version}-%{release}
Summary:        Record meetings and read along with their transcripts
License:        GPL-3.0-or-later AND Apache-2.0 AND MIT AND Unicode-3.0
URL:            https://github.com/codemyriad/zirmeto-gnome
Source0:        %{name}-%{version}.tar.xz
# The offline writing-down bundle, pinned with its sha256 in whistle/pins.json
# (keep these URLs equal to it; tests/test_packaging_pins.py checks). The
# build never downloads: meson runs whistle/fetch.py --offline, which checks
# every sha256 and stops on a mismatch.
# Whistle weights (Apache-2.0)
Source1:        https://huggingface.co/Cactus-Compute/whistle/resolve/ca5287601bef25af26dcf2e1b2bdc0843a7c19e5/whistle.cact
# Needle 3.3.0 engine wheel, for libneedle3.so (Apache-2.0)
Source2:        https://huggingface.co/Cactus-Compute/needle3/resolve/93e88ede867e4311c39151285e74df513e4b835b/python/cactus_needle-3.3.0-py3-none-manylinux2014_x86_64.whl
# cactus-needle 3.2.0 Python wrapper (Apache-2.0)
Source3:        https://files.pythonhosted.org/packages/e7/13/5f3a1c20b6643e83cd3f55c866217a0d539c343aaaf7de5253ce08ac16bf/cactus_needle-3.2.0-py3-none-any.whl
# Silero VAD (MIT)
Source4:        https://raw.githubusercontent.com/snakers4/silero-vad/63d4a2a7bfce8cd9bb39ed8fa0afcb5236d73e01/src/silero_vad/data/silero_vad.onnx
# ONNX Runtime 1.31.0 (MIT), the PyPI wheel for this distribution's Python,
# installed unpacked in %%{_libdir}/%%{name}/python instead of depending on
# the distribution's onnxruntime (whose sympy dependency can pull in
# hundreds of MB, TeX Live included, as weak dependencies). Only the
# recognition child loads it.
%if "%{?python3_version_nodots}" == "311"
Source5:        https://files.pythonhosted.org/packages/a6/72/6c57163b63b5343853d7f0619c4f424a6e53ee762d7263667ff004bfede1/onnxruntime-1.31.0-cp311-cp311-manylinux_2_28_x86_64.whl
%endif
%if "%{?python3_version_nodots}" == "312"
Source5:        https://files.pythonhosted.org/packages/6c/44/1e9e762b95b7da0a8424913a1ed7c38cdaf88624a3c41ddba24ebac88bc9/onnxruntime-1.31.0-cp312-cp312-manylinux_2_28_x86_64.whl
%endif
%if "%{?python3_version_nodots}" == "313"
Source5:        https://files.pythonhosted.org/packages/0d/ac/67ebbaab4b3083f2a6b27ee6c4aa400c7f8d6c72b5499aac7e4cd6ba74f5/onnxruntime-1.31.0-cp313-cp313-manylinux_2_28_x86_64.whl
%endif
%if "%{?python3_version_nodots}" == "314"
Source5:        https://files.pythonhosted.org/packages/30/2e/5c6ec7e26a097e97ee70f2dee68b8ca4d9d26701f2f33c3f8ab585cb89fe/onnxruntime-1.31.0-cp314-cp314-manylinux_2_28_x86_64.whl
%endif

# D16 Zirmeto C API and its private native ONNX Runtime; no model weights.
Source6:        https://raw.githubusercontent.com/codemyriad/sherpa-onnx-go-linux/03a94bc4bfc1e1bd455cd2fa62b93e8d73817a85/lib/x86_64-unknown-linux-gnu/libonnxruntime.so
Source7:        https://raw.githubusercontent.com/codemyriad/sherpa-onnx-go-linux/03a94bc4bfc1e1bd455cd2fa62b93e8d73817a85/lib/x86_64-unknown-linux-gnu/libsherpa-onnx-c-api.so
Source8:        https://raw.githubusercontent.com/codemyriad/sherpa-onnx-go-linux/03a94bc4bfc1e1bd455cd2fa62b93e8d73817a85/CASSINI-SHA256SUMS
Source9:        https://github.com/handy-computer/transcribe.cpp/archive/fcdf11ce393741db1bf7a84c9d3b6d74c6684866.tar.gz#/transcribe.cpp.tar.gz
# The engine is a pinned glibc x86_64 binary.
ExclusiveArch:  x86_64

# The app checks every file of the bundle against its pinned sha256, and of
# the private ONNX Runtime against its wheel's RECORD, before it loads
# anything, so nothing in them may be stripped or split into debuginfo; the
# rest of the package is Python.
%global debug_package %{nil}
%global __brp_strip %{nil}
%global __brp_strip_comment_note %{nil}
%global __brp_strip_static_archive %{nil}
%global __brp_strip_lto %{nil}
# libneedle3.so has the SONAME libneedle.so, and ONNX Runtime ships
# libonnxruntime_providers_shared.so; both are private to the app.
%global __provides_exclude_from ^(%{_datadir}/zirmeto/whistle|%{_libdir}/zirmeto)/.*$
# The C API's unversioned native ORT dependency is satisfied privately by
# the hash-checked sibling, preloaded by the worker. Keep libc/libstdc++ and
# other system dependencies generated normally. libtranscribe, libggml and libggml-base
# are private dependencies of the transcribe runtime in the same directory.
%global __requires_exclude ^(libonnxruntime\\.so\\((VERS_1\\.27\\.1)?\\)|libggml(-base)?\\.so\\.1\\(\\)|libtranscribe\\.so\\(\\))\\(64bit\\)$
# The private dist-info is outside site-packages, so the Python dependency
# generator skips it anyway; never let it read the METADATA, which lists
# packages the app does not use (protobuf, flatbuffers, sympy extras).
%global __requires_exclude_from ^%{_libdir}/zirmeto/python/onnxruntime-[^/]*\\.dist-info/.*$

BuildRequires:  meson >= 1.3
BuildRequires:  python3 >= 3.11
BuildRequires:  desktop-file-utils
BuildRequires:  gettext
BuildRequires:  python3-pytest
# The browser-protocol conformance runners used by the test suite
BuildRequires:  python3-jsonschema
BuildRequires:  python3-rfc3339-validator
# glib-compile-resources and glib-compile-schemas
BuildRequires:  glib2-devel
# The player, recorder and library monitor tests need PyGObject and the
# GStreamer elements; without them %%check skips those tests silently.
BuildRequires:  python3-gobject
# The CPU-count bridge of the writing-down bundle (whistle/cpu_limit.c)
BuildRequires:  gcc
BuildRequires:  gcc-c++
BuildRequires:  cmake
BuildRequires:  patch
# The speech pipeline tests (tests/test_speech_pipeline.py)
BuildRequires:  python3dist(numpy)
%if 0%{?suse_version}
# %%python3_version, which picks Source5 and the Python ABI
BuildRequires:  python-rpm-macros
BuildRequires:  AppStream
BuildRequires:  glib2-tools
BuildRequires:  hicolor-icon-theme
BuildRequires:  typelib-1_0-Gst-1_0
BuildRequires:  typelib-1_0-Gtk-4_0
BuildRequires:  typelib-1_0-Adw-1
BuildRequires:  gstreamer-plugins-base
BuildRequires:  gstreamer-plugins-good
%else
BuildRequires:  python3-rpm-macros
BuildRequires:  appstream
BuildRequires:  gobject-introspection
BuildRequires:  gtk4
BuildRequires:  libadwaita
BuildRequires:  gstreamer1
BuildRequires:  gstreamer1-plugins-base
BuildRequires:  gstreamer1-plugins-good
%endif

Requires:       pulseaudio-utils
Requires:       python3 >= 3.11
# The private ONNX Runtime is built for this Python's ABI.
Requires:       python(abi) = %{python3_version}
Requires:       python3-gobject
# Writing meetings down offline. Both Fedora and openSUSE provide this name;
# on Tumbleweed only the primary Python flavour does, which is what we want.
Requires:       python3dist(numpy)
Recommends:     python3dist(sentencepiece)
%if 0%{?suse_version}
# hicolor-icon-theme comes with GTK; openSUSE's rpmlint rejects requiring it.
Requires:       libzstd1
Requires:       typelib-1_0-Gtk-4_0 >= 4.14
Requires:       typelib-1_0-Adw-1 >= 1.5
Requires:       typelib-1_0-Gst-1_0
Requires:       gstreamer-plugins-base
Requires:       gstreamer-plugins-good
Recommends:     gstreamer-plugin-pipewire
# M4A/AAC import (L-25): an AAC decoder; MP3 and WAV are in plugins-good.
Recommends:     gstreamer-plugins-libav
%else
Requires:       hicolor-icon-theme
Requires:       libzstd
Requires:       gtk4 >= 4.14
Requires:       libadwaita >= 1.5
# GTK's typelib needs cairo-1.0.typelib, which only this package ships;
# without it Gtk fails to import on a minimal install.
Requires:       gobject-introspection
Requires:       gstreamer1
Requires:       gstreamer1-plugins-base
Requires:       gstreamer1-plugins-good
Recommends:     pipewire-gstreamer
# M4A/AAC import (L-25): an AAC decoder; MP3 and WAV are in plugins-good.
Recommends:     gstreamer1-plugin-libav
%endif

%description
Zirmeto plays meeting recordings in the Zirmeto portable meeting format:
ordinary Ogg Opus files that carry their own word-by-word transcript,
speaker names and summary.

Zirmeto also records meetings: the microphone and desktop audio through a
PulseAudio-compatible sound server such as PipeWire, and, with its companion
extension for Chromium-based browsers, each audio source of a WebRTC meeting
on its own track. The extension's native messaging hosts are included; they
are registered per user, never system-wide.

It highlights the spoken word as the recording plays, lets you click any
word to play from there, see participants, search the transcript, read the
summary, verify that the audio matches its transcript, and export the
transcript as text or WebVTT subtitles.

It writes recorded meetings down on this computer, without a network
connection: the package includes the Whistle speech recognition weights and
Needle engine (Apache-2.0), the Silero voice activity detector (MIT) and,
for the recognition process only, ONNX Runtime (MIT), and runs them with
NumPy on the CPU. Nothing is downloaded and no telemetry is sent.

%prep
%autosetup -p1
mkdir -p .whistle-cache
cp -p %{SOURCE1} .whistle-cache/whistle.cact
cp -p %{SOURCE2} .whistle-cache/engine.whl
cp -p %{SOURCE3} .whistle-cache/wrapper.whl
cp -p %{SOURCE4} .whistle-cache/silero_vad.onnx
%{!?SOURCE5:echo "No pinned ONNX Runtime wheel for Python %{python3_version}; see whistle/pins.json" >&2; exit 1}
cp -p %{SOURCE5} .whistle-cache/

mkdir -p .sherpa-cache
cp -p %{SOURCE6} .sherpa-cache/libonnxruntime.so
cp -p %{SOURCE7} .sherpa-cache/libsherpa-onnx-c-api.so
cp -p %{SOURCE8} .sherpa-cache/CASSINI-SHA256SUMS
mkdir -p .transcribe-cache
cp -p %{SOURCE9} .transcribe-cache/transcribe.cpp.tar.gz

%build
%meson -Dpackaging=rpm -Dpytest_parallel=true -Dwhistle=enabled -Dwhistle_cache=.whistle-cache -Dsherpa=enabled -Dsherpa_cache=.sherpa-cache -Dtranscribe=enabled
%meson_build

%install
# openSUSE strips in its own brp scripts; see debug_package above.
export NO_BRP_STRIP_DEBUG=true
# The D16-pinned C API has a trailing empty RUNPATH entry. Do not patch the
# approved binary: the worker verifies hashes and preloads its exact native
# ORT by absolute path before the C API. Allow only this RPM diagnostic;
# retain checks for invalid/insecure paths and all other RUNPATH failures.
export QA_RPATHS=0x0010
%meson_install
mkdir -p %{buildroot}%{_datadir}/licenses/%{name}/sherpa
cp -p sherpa/NOTICE.md sherpa/LICENSE-sherpa-Apache-2.0.txt sherpa/LICENSE-ONNXRuntime-MIT.txt %{buildroot}%{_datadir}/licenses/%{name}/sherpa/
# Meson installs the launchers 0555; packaging policy wants 0755.
chmod 0755 %{buildroot}%{_bindir}/%{name} %{buildroot}%{_bindir}/zirmeto-browser-host \
  %{buildroot}%{_bindir}/zirmeto-browser-control-host \
  %{buildroot}%{_datadir}/zirmeto/browser-extension/install-host.py
# po/LINGUAS may list no languages yet; an empty list is fine.
%find_lang %{name} || : > %{name}.lang
# rpm rejects an empty -f list, so the package's data directory goes in it.
echo "%%dir %{_datadir}/zirmeto" >> %{name}.lang

%check
# A missing GTK/Adw typelib fails the check instead of skipping the
# application tests (G11: CI's Source job relies on this one).
export ZIRMETO_TEST_REQUIRE_GTK=1
%meson_test --num-processes=2
# CI keeps the test logs (durations, junit): build-aux/rpm/build.sh defines
# zirmeto_test_logs, since rpm >= 4.20 removes the build directory afterwards.
%{?zirmeto_test_logs:cp -a %{_vpath_builddir}/meson-logs/. %{zirmeto_test_logs}/}
# Catches anything that changed the installed bundle, such as stripping.
python3 whistle/verify.py %{buildroot}%{_datadir}/zirmeto/whistle
python3 whistle/verify.py --onnxruntime %{buildroot}%{_libdir}/zirmeto/python
python3 sherpa/fetch.py --cache .sherpa-cache --verify %{buildroot}%{_libdir}/zirmeto/sherpa

%files -f %{name}.lang
%license COPYING
%license src/zirmeto/CLDR-LICENSE.txt
%license whistle/NOTICE.md whistle/LICENSE-Apache-2.0.txt whistle/LICENSE-Silero-MIT.txt
%license whistle/LICENSE-ONNXRuntime-MIT.txt
%license %{_datadir}/licenses/%{name}/sherpa
%doc README.md NEWS
%{_bindir}/%{name}
%{_bindir}/zirmeto-browser-host
%{_bindir}/zirmeto-browser-control-host
%{_datadir}/zirmeto/*
%{_libdir}/zirmeto
%{_datadir}/applications/io.codemyriad.Zirmeto.desktop
%{_datadir}/metainfo/io.codemyriad.Zirmeto.metainfo.xml
%{_datadir}/glib-2.0/schemas/io.codemyriad.Zirmeto.gschema.xml
%{_datadir}/icons/hicolor/scalable/apps/io.codemyriad.Zirmeto.svg
%{_datadir}/icons/hicolor/symbolic/apps/io.codemyriad.Zirmeto-symbolic.svg
%dir %{_datadir}/dbus-1
%dir %{_datadir}/dbus-1/services
%{_datadir}/dbus-1/services/io.codemyriad.Zirmeto.service
%{_mandir}/man1/zirmeto.1*

%changelog
* Thu Dec 10 2026 Silvio Tomatis <silviot@gmail.com> - 0.4.4-1
- Show live transcripts and speakers while recording.
- Add local semantic search.
- Update Browser Companion to 0.2.40 and improve recording reliability.

* Mon Nov 16 2026 Silvio Tomatis <silviot@gmail.com> - 0.4.3-1
- Refresh Library, recording, speaker naming and transcription progress.
- Add title search, stars, in-app Trash, Saved voices and more import/export formats.
- Improve long transcripts, recording dates and imported Opus voice notes.
- Prefer downloaded Parakeet Ultra and bundle browser companion 0.2.31.
- After upgrading, log out and back in so the new version takes effect.

* Sun Nov 08 2026 Silvio Tomatis <silviot@gmail.com> - 0.4.2-1
- Add listen-by-speaker playback, timeline/transcript actions and shortcuts.
- Fix Nextcloud discovery; show participant names, companion health and fallback alerts.
- Keep broker diagnostics and replace legacy cassini-viewer packages cleanly.
- Bundle companion 0.2.25; call-signal groundwork has no verified site detection yet.
- After upgrading, log out and back in so the new version takes effect.

* Fri Nov 06 2026 Silvio Tomatis <silviot@gmail.com> - 0.4.1-1
- Fix wrapping speaker names and screen-reader playback in Search.
- Keep browser Stop and automatic-recording choices through saving.
- Buffer browser audio through brief computer stalls; keep Stop responsive.
- Update the browser companion to 0.2.15 for steadier recording timing.
- After upgrading, log out and back in so the new version takes effect.

* Thu Nov 05 2026 Silvio Tomatis <silviot@gmail.com> - 0.4.0-1
- First release as Zirmeto.
- Recording starts reliably on a silent computer; sources that cannot open say why.
- Silent sources are saved as exact silence; one track placement everywhere (D55).
- Browser recordings set up and connect from Zirmeto, survive reloads, share one clock.
- Live spectrogram, Recording details, test recording; Trash with Undo; translations.

* Fri Oct 30 2026 Silvio Tomatis <silviot@gmail.com> - 0.3.0-2
- Use the clean Zirmeto identity without development-build migration.

* Thu Oct 29 2026 Silvio Tomatis <silviot@gmail.com> - 0.3.0-1
- Add the meeting Library, independent browser capture and Flatpak companion.
- Bundle writing down; offer Parakeet Ultra, speaker separation and saved voices.
- Preserve native input gaps without accumulating device-clock drift.

* Tue Oct 27 2026 Silvio Tomatis <silviot@gmail.com> - 0.2.0-1
- Record meetings: microphone and desktop audio, and browser meetings
  per source through the companion extension and its native hosts.
- Name missing libraries and GStreamer plugins at startup instead of failing.
- Package for Fedora, openSUSE, Arch Linux and Alpine as well as Debian.

* Thu Oct 15 2026 Silvio Tomatis <silviot@gmail.com> - 0.1.1-1
- Fix transcript-click crashes and GTK label sizing warnings.
- Remove participant hiding and port inline interjection grouping.
- Preserve interjections in plain-text exports.

* Thu Oct 15 2026 Silvio Tomatis <silviot@gmail.com> - 0.1.0-1
- First release.
