# SPDX-License-Identifier: GPL-3.0-or-later
"""File-only Whistle spike worker. No engine import occurs in the GTK process."""

import base64
import csv
import hashlib
import importlib
import json
import os
import platform
import sys
import sysconfig
import time
import wave
from contextlib import contextmanager
from pathlib import Path

PRIVACY = {"NEEDLE_TELEMETRY": "0", "DO_NOT_TRACK": "1", "HF_HUB_OFFLINE": "1", "ORT_DISABLE_TELEMETRY": "1"}
MAX_SECONDS = 30


def guarded_load(loader):
    for name, value in PRIVACY.items():
        if os.environ.get(name) != value:
            raise RuntimeError(f"Whistle privacy guard: {name} must be {value} before loading")
    return loader()


_VERIFIED_BUNDLE_IDENTITY = {}


def _verify_bundle_files(bundle, *, detector_only=False):
    bundle = Path(bundle).resolve()
    pins_bytes = (bundle / "pins.json").read_bytes()
    pins = json.loads(pins_bytes)
    manifest = json.loads((bundle / "manifest.json").read_text())
    if pins["platform"] != "manylinux2014_x86_64" or platform.machine() != "x86_64" or sys.platform != "linux":
        raise RuntimeError("This spike bundles only the pinned Linux glibc x86_64 engine")
    for name, expected in pins["installed"].items():
        if manifest.get(name) != expected:
            raise ValueError("Whistle manifest differs from pins")
    if set(manifest) != {*pins["installed"], "libzirmeto_whistle_cpu.so"}:
        raise ValueError("Unexpected Whistle bundle manifest")
    if detector_only:
        # The two optional recognizers only open the VAD from this bundle.
        if "silero_vad.onnx" not in pins["installed"]:
            raise ValueError("Missing Silero pin")
        manifest = {"silero_vad.onnx": pins["installed"]["silero_vad.onnx"]}
    for name, expected in manifest.items():
        if hashlib.sha256((bundle / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Whistle bundle SHA256 mismatch: {name}")
    return bundle, pins_bytes


def verify_bundle_with_identity(bundle):
    bundle, pins_bytes = _verify_bundle_files(bundle)
    return bundle, "whistle@" + hashlib.sha256(pins_bytes).hexdigest()


def verify_bundle(bundle):
    verified, identity = verify_bundle_with_identity(bundle)
    _VERIFIED_BUNDLE_IDENTITY[verified] = identity
    return verified


@contextmanager
def loading_recognizer(factory, model_path, runtime_path):
    """Load a recognizer off the main worker thread while it prepares Silero."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-asr-load") as pool:
        pending = pool.submit(factory, model_path, runtime_path)
        try:
            yield pending
        except BaseException:
            if pending.exception() is None:
                pending.result().close()
            raise


def speech_detector(bundle):
    """Set up the private Python ORT on the main thread of the speech process."""
    bundle, _ = _verify_bundle_files(bundle, detector_only=True)
    runtime = onnxruntime_dir()
    if runtime is not None:
        sys.path.insert(0, str(verify_onnxruntime(runtime)))
    from zirmeto.speech_pipeline import SpeechDetector

    return bundle, SpeechDetector(bundle / "silero_vad.onnx")


def onnxruntime_dir(config=None):
    """The app's private ONNX Runtime for this Python, or None.

    Packages install the pinned upstream wheel, unpacked, in a private
    directory (meson writes its path to paths.json next to this module); only
    the recognition child puts it on sys.path. Without one for this Python's
    ABI (a source run, or a Python upgrade the package was not rebuilt for),
    the child uses whatever onnxruntime the Python itself has. Import-free,
    so the GTK process can ask too.
    """
    config = Path(config) if config else Path(__file__).with_name("paths.json")
    try:
        configured = json.loads(config.read_text())["onnxruntime"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not configured:
        return None
    path = Path(configured)
    extension = path / "onnxruntime" / "capi" / ("onnxruntime_pybind11_state" + sysconfig.get_config_var("EXT_SUFFIX"))
    return path if extension.is_file() else None


def verify_onnxruntime(path):
    """Check every file of the private ONNX Runtime against its wheel's RECORD."""
    path = Path(path).resolve()
    records = list(path.glob("onnxruntime-*.dist-info/RECORD"))
    if len(records) != 1:
        raise ValueError(f"Expected one onnxruntime dist-info RECORD in {path}")
    record = records[0].relative_to(path).as_posix()
    expected = {}
    for row in csv.reader(records[0].read_text().splitlines()):
        if row and row[0] != record:
            algorithm, _, digest = row[1].partition("=")
            if algorithm != "sha256":
                raise ValueError(f"Unexpected ONNX Runtime RECORD hash for {row[0]}")
            expected[row[0]] = digest
    for file in sorted(path.rglob("*")):
        # Byte-compiled caches are not in RECORD; a package may add them.
        if file.is_dir() or "__pycache__" in file.parts:
            continue
        name = file.relative_to(path).as_posix()
        if name == record:
            continue
        if name not in expected:
            raise ValueError(f"Unexpected ONNX Runtime file: {name}")
        digest = base64.urlsafe_b64encode(hashlib.sha256(file.read_bytes()).digest()).rstrip(b"=").decode()
        if digest != expected[name]:
            raise ValueError(f"ONNX Runtime SHA256 mismatch: {name}")
    if not (path / "onnxruntime/__init__.py").is_file() or not list(
        path.glob("onnxruntime/capi/onnxruntime_pybind11_state.*.so")
    ):
        raise ValueError(f"Incomplete ONNX Runtime in {path}")
    return path


def block_network(event, _args):
    if event.startswith("socket."):
        raise RuntimeError("Network access is disabled in the Whistle worker")


def emit(kind, **values):
    print(json.dumps(dict(type=kind, **values), ensure_ascii=False), flush=True)


def main(bundle):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from zirmeto.session_follower import StdinLineReader, run_follow_loop
    from zirmeto.speech_threads import background_worker_priority

    background_worker_priority()
    # Guard wraps the actual wrapper/model constructor, not just the command entry.
    bundle = verify_bundle(bundle)
    model_identity = _VERIFIED_BUNDLE_IDENTITY.pop(bundle, None)
    if model_identity is None:
        from zirmeto.recognition_cache import whistle_identity

        model_identity = whistle_identity(bundle)
    runtime = onnxruntime_dir()
    if runtime is not None:
        sys.path.insert(0, str(verify_onnxruntime(runtime)))
    os.environ["NEEDLE3_LIB_PATH"] = str(bundle / "libneedle3.so")
    sys.addaudithook(block_network)
    sys.path.insert(0, str(bundle / "wrapper.whl"))
    model = guarded_load(lambda: importlib.import_module("needle").Whistle(weights=bundle / "whistle.cact"))
    emit(
        "ready",
        pid=os.getpid(),
        threads=len(list(Path("/proc/self/task").iterdir())),
        modelIdentity=model_identity,
    )
    from zirmeto.diarization_audio import close_diarization_store, discard_staged_for_track
    from zirmeto.worker_diarization import WarmDiarizer

    reader = StdinLineReader(sys.stdin)
    detector = None
    prefix_store = {}
    diarization_store = {}
    warm_diarizer = WarmDiarizer()
    try:
        while line := reader.readline():
            message = json.loads(line)
            msg_type = message.get("type")
            if msg_type == "quit":
                return 0
            if msg_type == "follow":
                action, detector = run_follow_loop(
                    model,
                    bundle,
                    message,
                    emit,
                    reader=reader,
                    detector=detector,
                    prefix_store=prefix_store,
                    diarization_store=diarization_store,
                    warm_diarizer=warm_diarizer,
                )
                if action != "continue":
                    return 0
                continue
            if msg_type == "follow-stop":
                if message.get("drain", True) is False:
                    prefix_store.clear()
                    close_diarization_store(diarization_store)
                    warm_diarizer.close()
                emit(
                    "follow-stopped",
                    directory=message.get("directory"),
                    segments=0,
                    prefixes=len(prefix_store),
                    diarizationStaged=len({id(v) for v in diarization_store.values()}),
                    diarizerWarmed=warm_diarizer.model is not None,
                )
                continue
            if msg_type == "voiceprints":
                from zirmeto.worker_voices import request

                request(message, emit)
                continue
            if msg_type == "pipeline":
                tracks = message.get("tracks")
                if not isinstance(tracks, list) or not 1 <= len(tracks) <= 64:
                    raise ValueError("Expected one to 64 capture tracks")
                for track in tracks:
                    if (
                        not isinstance(track, dict)
                        or not isinstance(track.get("id"), str)
                        or not isinstance(track.get("path"), str)
                    ):
                        raise ValueError("Invalid capture track")
                from zirmeto.speech_pipeline import SpeechDetector, process_tracks
                from zirmeto.worker_diarization import complete, estimate

                if detector is None:
                    detector = SpeechDetector(bundle / "silero_vad.onnx")
                options = message.get("diarization")
                try:
                    try:
                        summary = process_tracks(
                            model,
                            tracks,
                            bundle / "silero_vad.onnx",
                            emit,
                            extra_seconds=estimate(tracks, options),
                            recognition_cache=message.get("recognitionCache"),
                            detector=detector,
                            prefix_store=prefix_store,
                            on_prefix_mismatch=lambda tr: discard_staged_for_track(diarization_store, tr),
                        )
                    finally:
                        prefix_store.clear()
                    summary = complete(
                        summary,
                        tracks,
                        options,
                        emit,
                        diarization_store=diarization_store,
                        warm_diarizer=warm_diarizer,
                    )
                finally:
                    close_diarization_store(diarization_store)
                    warm_diarizer.close()
                emit("complete", **summary)
                continue
            if msg_type != "transcribe" or not isinstance(message.get("path"), str):
                raise ValueError("Expected transcribe request with local WAV path")
            path = message["path"]
            with wave.open(path, "rb") as audio:
                if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getcomptype()) != (
                    1,
                    2,
                    16000,
                    "NONE",
                ) or not 0 < audio.getnframes() <= MAX_SECONDS * 16000:
                    raise ValueError("Expected at most 30 seconds of PCM16 mono 16 kHz")
            started = time.monotonic()
            result = model.transcribe(path, language=None)
            emit("result", text=result["text"], pid=os.getpid(), seconds=time.monotonic() - started)
        return 0
    finally:
        close_diarization_store(diarization_store)
        warm_diarizer.close()
        reader.close()


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from zirmeto.inference_gate import speech_priority

    try:
        with speech_priority():
            sys.exit(main(sys.argv[1]))
    except Exception as error:
        emit("error", message=str(error))
        sys.exit(1)
