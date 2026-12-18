#!/usr/bin/env python3
# Smoke-test an installed Zirmeto, for the package build scripts:
#   python3 -I build-aux/smoke-installed.py [datadir] [--whistle GOLDENS]
# datadir defaults to /usr/share/zirmeto. Runs the launcher's startup
# check, then fails unless every playback and recording GStreamer element is
# present: the app only warns about those, but a package must pull them in.
#
# --whistle GOLDENS (a copy of tests/whistle) also writes a meeting down the
# way the installed app does: it checks the installed bundle's hashes, that
# the package's private ONNX Runtime matches this Python and its wheel's
# RECORD, and that the GTK process cannot import ONNX Runtime (the package
# must not pull in the distribution's), then runs the installed worker
# on both D11 goldens (tests/whistle/pipeline_probe.py): segments and word
# texts exact, word times within 80 ms (D11.3). It refuses to run unless the
# only network interface is loopback, so run it in a container started with
# --network none (or flatpak run --unshare=network).
#
# --engines checks the installed engines' payloads the same way (the Whistle
# bundle's hashes, private ONNX Runtime, pinned Parakeet and Cohere runtimes, no
# network) without decoding the goldens, and imports, uses and checks the
# bundle's NumPy wheel against its RECORD (the devel bundle's NumPy stage comes
# from the flatpak-builder cache, the stable bundle's is built fresh). CI's Flatpak job uses it for the devel
# bundle only: its engines come from the same pinned sources as the stable
# bundle's, which runs the full goldens in the same job (F, D20).
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path


def verify_record(name, removed=("*.la", "*.a")):
    """Check every file a wheel installed in site-packages against its RECORD.

    Console scripts outside site-packages are skipped, and so are files whose
    name matches `removed`: the Flatpak manifests' unrooted cleanup globs, which
    delete them wherever they are (NumPy's static libraries among them). A
    missing RECORD, file or SHA-256 match exits. RECORD is read directly:
    Distribution.files leaves out missing files."""
    import base64
    import csv
    import fnmatch
    import hashlib
    import posixpath
    from importlib import metadata

    try:
        distribution = metadata.distribution(name)
    except metadata.PackageNotFoundError:
        sys.exit(f"installed {name} has no distribution metadata")
    rows = [row for row in csv.reader((distribution.read_text("RECORD") or "").splitlines()) if row]
    rows = [
        row
        for row in rows
        if len(row) > 1
        and row[1]
        and not row[0].startswith("../")
        and not any(fnmatch.fnmatch(posixpath.basename(row[0]), glob) for glob in removed)
    ]
    if not rows:
        sys.exit(f"installed {name} has no hashed RECORD to check its files against")
    for path, hashed, *_ in rows:
        algorithm, _, expected = hashed.partition("=")
        if algorithm != "sha256":
            sys.exit(f"installed {name} RECORD uses {algorithm} for {path}, not sha256")
        try:
            data = Path(distribution.locate_file(path)).read_bytes()
        except OSError as error:
            sys.exit(f"installed {name} is incomplete: {path}: {error}")
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        if digest != expected:
            sys.exit(f"installed {name} does not match its RECORD: {path}")
    return distribution


def verify_numpy():
    """Import the bundle's NumPy, check it against its RECORD and compute with it.

    The Flatpak devel bundle's python3-numpy stage usually comes from the
    flatpak-builder cache (G8) while the stable bundle builds it fresh, so
    without the devel goldens this is what exercises the devel bundle's NumPy."""
    import numpy

    distribution = verify_record("numpy")
    if Path(numpy.__file__).resolve().parent != Path(distribution.locate_file("numpy")).resolve():
        sys.exit(f"NumPy imported from {numpy.__file__}, not from its checked RECORD")
    matrix = numpy.arange(12, dtype=numpy.float32).reshape(3, 4)
    samples = numpy.frombuffer(numpy.arange(4, dtype=numpy.int16).tobytes(), dtype=numpy.int16)
    if float(numpy.trace(matrix @ matrix.T)) != 506.0 or float(numpy.exp(samples * 0.0).sum()) != 4.0:
        sys.exit("NumPy smoke computation gave a wrong result")
    return numpy.__version__


def verify_cohere(datadir, identity):
    """Load the installed ABI and CPU backend in an isolated child without model weights."""
    from zirmeto.transcribe_runtime import INFERENCE_LIBRARY_NAME

    entries = [p for p in identity.get("nativeFiles", {}) if Path(p).name == INFERENCE_LIBRARY_NAME]
    if len(entries) != 1:
        sys.exit("installed build identity is missing the private Cohere inference library")
    entry = datadir.parents[1] / entries[0]
    env = dict(os.environ, ORT_DISABLE_TELEMETRY="1")
    for key in (
        "ZIRMETO_TRANSCRIBE_LIB", "ZIRMETO_TRANSCRIBE_BUNDLE", "GGML_BACKEND_PATH", "LD_PRELOAD", "LD_LIBRARY_PATH"
    ):
        env.pop(key, None)
    # As in the native smoke test, the missing model must fail *after* CPU
    # discovery. A load failure, ABI mismatch or missing backend is a bug.
    probe = """
import ctypes
import os
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from zirmeto import cohere, cohere_abi, transcribe_runtime
entry = transcribe_runtime.library_path()
if entry != Path(sys.argv[2]) or not transcribe_runtime.available():
    sys.exit(f"unexpected installed Cohere library: {entry}, expected {sys.argv[2]}")
native = cohere._load_native(None)
session = ctypes.c_void_p()
status = native.open(os.fsencode(Path(sys.argv[1]) / "missing.gguf"), 1, ctypes.byref(session))
if session.value or status not in (cohere_abi.TRANSCRIBE_ERR_FILE_NOT_FOUND, cohere_abi.TRANSCRIBE_ERR_GGUF):
    sys.exit(f"installed Cohere CPU backend failed: {native.message(status)}")
"""
    subprocess.run([sys.executable, "-I", "-B", "-c", probe, datadir, entry], env=env, check=True, timeout=30)
    print(f"Cohere inference ABI and CPU backend verified in {entry.parent}")


parser = argparse.ArgumentParser()
parser.add_argument("datadir", nargs="?", default="/usr/share/zirmeto", type=Path)
parser.add_argument("--whistle", type=Path, metavar="GOLDENS", help="also run the offline D11 goldens")
parser.add_argument("--parakeet", type=Path, metavar="MODEL", help="also run D16 using cached fixture weights")
parser.add_argument("--parakeet-tests", type=Path, metavar="TESTS", help="path to tests/parakeet")
parser.add_argument("--engines", action="store_true", help="verify the installed engines offline, no goldens")
args = parser.parse_args()
if args.engines and (args.whistle or args.parakeet):
    parser.error("--engines verifies the payloads only; --whistle and --parakeet already do that and more")
if args.parakeet and not args.parakeet_tests:
    parser.error("--parakeet requires --parakeet-tests")

# D45.2/D51: every package must be a fresh current-name installation, not a
# compatibility layout. This check also runs inside the installed Flatpak.
prefix = args.datadir.parents[1]
required = [prefix / "bin/zirmeto", args.datadir / "zirmeto/__init__.py",
            args.datadir / "zirmeto.gresource",
            prefix / "share/glib-2.0/schemas/io.codemyriad.Zirmeto.gschema.xml"]
obsolete = [prefix / "bin/cassini-talk", prefix / "share/applications/io.codemyriad.CassiniTalk.desktop", prefix / "bin/cassini-viewer", prefix / "share/cassini-viewer",
            args.datadir / "cassini_viewer",
            prefix / "share/glib-2.0/schemas/com.gocassini.Viewer.gschema.xml"]
if any(not path.is_file() for path in required) or any(path.exists() or path.is_symlink() for path in obsolete):
    sys.exit("clean Zirmeto installation layout does not match the package")
print("clean Zirmeto command, Python package, resource and schema verified")

sys.path.insert(0, str(args.datadir))
from zirmeto.spectro_native import helper  # noqa: E402

assert helper() is not None, "Recording indicator native helper missing"
print("recording indicator C helper ABI verified")

from zirmeto import runtime  # noqa: E402

runtime.check()  # exits with a readable message if a library is missing or too old
from zirmeto.installed_build import read, verified  # noqa: E402

identity = read(args.datadir / "build-info.json")
if not verified(identity, args.datadir, args.datadir.parents[1] / "bin/zirmeto"):
    sys.exit("installed build identity does not match the package payload")
print("installed build identity verified: " + identity["buildId"])

# Single-file Flatpak bundles must carry these too: a separate .Locale ref
# is not part of the bundle. Exercise real installed MO lookup in every
# package, including a worker that never ran the GUI launcher's setup.
from zirmeto.i18n import gettext as ui_text  # noqa: E402
from zirmeto.i18n import using_language  # noqa: E402
from zirmeto.strings import text as catalog_text  # noqa: E402

for tag, ui_language, expected in [
    ("en", "en", "Open…"), ("it", "it", "Apri…"), ("fr", "fr", "Ouvrir…"),
    ("es", "es", "Abrir…"), ("pt_BR", "pt-BR", "Abrir…"), ("pt_PT", "pt-PT", "Abrir…"),
]:
    if not (args.datadir.parent / "locale" / tag / "LC_MESSAGES/zirmeto.mo").is_file():
        sys.exit("installed UI catalog is missing: " + tag)
    with using_language(ui_language):
        if ui_text("Open…") != expected or not catalog_text("common.record"):
            sys.exit("installed UI catalog lookup failed: " + tag)
if not (args.datadir / "zirmeto/CLDR-LICENSE.txt").is_file():
    sys.exit("installed CLDR license is missing")
print("all six installed UI languages and CLDR notice verified")
from gi.repository import Adw, Gst, Gtk  # noqa: E402

gtk = f"{Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}"
adw = f"{Adw.get_major_version()}.{Adw.get_minor_version()}.{Adw.get_micro_version()}"
print(f"GTK {gtk}, libadwaita {adw}, {Gst.version_string()}")
missing = runtime.missing_gst_elements(Gst.ElementFactory.find, runtime.all_elements())
if missing:
    sys.exit("smoke test failed: missing GStreamer elements: " + ", ".join(missing))
print("smoke test passed: " + ", ".join(runtime.all_elements()))

# D18.2 needs a read-only Pulse metadata query in every native/Flatpak package.
# --version proves the installed tool runs without contacting any audio server.
try:
    subprocess.run(["pactl", "--version"], check=True, capture_output=True, text=True, timeout=3)
except (OSError, subprocess.SubprocessError) as error:
    sys.exit(f"muted-output observation smoke test failed: pactl is unavailable: {error}")
print("muted-output observation query tool available")


# ModelStore uses ctypes, so ELF dependency scanners cannot discover libzstd.
# Exercise the installed app's loader in the same fresh/offline package smoke
# used for both recognition engines, including the Flatpak runtime.
from zirmeto.zstd_stream import library as zstd_library  # noqa: E402

zstd = zstd_library()
stream = zstd.ZSTD_createDStream()
if not stream:
    sys.exit("model unpack smoke test failed: could not create a Zstandard stream")
try:
    if zstd.ZSTD_isError(zstd.ZSTD_initDStream(stream)):
        sys.exit("model unpack smoke test failed: could not initialise libzstd")
finally:
    zstd.ZSTD_freeDStream(stream)
print("model unpack runtime smoke test passed: libzstd")

if args.whistle or args.engines:
    import importlib.util

    from zirmeto.transcription import unavailable_reason
    from zirmeto.whistle_worker import onnxruntime_dir, verify_bundle, verify_onnxruntime

    bundle = args.datadir / "whistle"
    verify_bundle(bundle)  # every hash in manifest.json: nothing stripped or moved
    runtime = onnxruntime_dir()
    if runtime is None:
        sys.exit("writing-down smoke test failed: no private ONNX Runtime for this Python")
    verify_onnxruntime(runtime)  # every file against the wheel's RECORD
    if importlib.util.find_spec("onnxruntime") is not None:
        sys.exit("writing-down smoke test failed: this Python has its own onnxruntime; the package must not need it")
    reason = unavailable_reason(bundle)
    if reason:
        sys.exit(f"writing-down smoke test failed: {reason}")
    interfaces = {name for _, name in socket.if_nameindex()}
    if interfaces != {"lo"}:
        sys.exit(f"writing-down smoke test must run without a network, but this has {sorted(interfaces)}")
    verify_cohere(args.datadir, identity)
    if args.whistle:
        env = dict(os.environ, ZIRMETO_WHISTLE_NETWORK_NONE="1", PYTHONDONTWRITEBYTECODE="1")
        with tempfile.TemporaryDirectory() as temporary:
            report = Path(temporary) / "golden.json"
            probe = subprocess.run(
                [sys.executable, str(args.whistle / "pipeline_probe.py"), str(bundle), str(report)]
                + ["--modules", str(args.datadir)],
                env=env,
                capture_output=True,
                text=True,
                cwd=temporary,
            )
            if probe.returncode != 0:
                print(probe.stdout[-20000:], probe.stderr, sep="\n", file=sys.stderr)
                sys.exit("writing-down smoke test failed: the D11 goldens did not match")
            result = json.loads(report.read_text())
        import numpy

        pinned = json.loads((bundle / "pins.json").read_text())["onnxruntime"]["version"]
        if result["vad"]["version"] != pinned:
            sys.exit(f"writing-down smoke test failed: the child ran ONNX Runtime {result['vad']['version']}, not {pinned}")
        print(f"NumPy {numpy.__version__}, private ONNX Runtime {pinned} in {runtime}, {result['vad']['providers']}")
        for case in result["cases"]:
            print(
                f"{case['golden']}: {case['segments']} segments exact, {case['words']} words, "
                f"text exact {case['wordTextMatches']}, max word time difference {case['maxBoundaryDeltaMs']} ms, "
                f"runner variant {case['runnerVariant']}"
            )
        print("writing-down smoke test passed offline (D11.3)")

if args.parakeet or args.engines:
    from zirmeto.sherpa_runtime import runtime_path, verify_runtime

    verify_runtime(runtime_path())
if args.parakeet:
    # No model download, no distro engine, and no fallback to a source build.
    with tempfile.TemporaryDirectory() as temporary:
        subprocess.run(
            [
                "bash",
                str(args.parakeet_tests / "run.sh"),
                "--installed",
                str(args.datadir),
                str(args.parakeet),
                temporary,
            ],
            check=True,
        )
    print("Parakeet package smoke passed offline: two goldens and two real FIFO jobs")
if args.engines:
    print(f"NumPy {verify_numpy()} imported, computed with and checked against its RECORD")
    print("installed engine payloads verified offline; goldens not requested")
