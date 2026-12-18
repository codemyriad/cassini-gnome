# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1288 per-job Cohere Transcribe 2 Nano recognizer. No network; Python ORT is only for shared Silero."""

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from zirmeto.speech_threads import background_worker_priority
from zirmeto.whistle_worker import PRIVACY, emit, onnxruntime_dir, verify_bundle, verify_onnxruntime


def block_network(event, _args):
    if event.startswith("socket."):
        raise RuntimeError("Network access is disabled in the Cohere Transcribe worker")


def configure_job(model, message, prefix_store):
    style = message.get("transcriptStyle", "clean")
    if style not in ("clean", "verbatim"):
        raise ValueError("Invalid Cohere transcript style")
    if style != model.transcript_style:
        prefix_store.clear()
    model.transcript_style = style


def _speech_detector(bundle):
    bundle = verify_bundle(bundle)
    runtime = onnxruntime_dir()
    if runtime is not None:
        sys.path.insert(0, str(verify_onnxruntime(runtime)))
    from zirmeto.speech_pipeline import SpeechDetector

    return bundle, SpeechDetector(bundle / "silero_vad.onnx")


@contextmanager
def _loading_model(model_path, runtime_path):
    """Overlap GGUF verification and loading with the main thread's Silero setup."""
    from zirmeto.cohere import CohereTranscribe

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-load-gguf") as pool:
        pending = pool.submit(CohereTranscribe, model_path, runtime_path)
        try:
            yield pending
        except BaseException:
            if pending.exception() is None:
                pending.result().close()
            raise


def main(bundle, model_path, runtime_path):
    if any(os.environ.get(key) != value for key, value in PRIVACY.items()):
        raise RuntimeError("Speech privacy flags must be set before loading Cohere Transcribe")
    background_worker_priority()
    sys.addaudithook(block_network)
    with _loading_model(model_path, runtime_path) as pending:
        bundle, detector = _speech_detector(bundle)
        from zirmeto.cohere_model import MODEL_TAG
        from zirmeto.diarization_audio import close_diarization_store, discard_staged_for_track
        from zirmeto.recognition_cache import cohere_identity
        from zirmeto.session_follower import StdinLineReader, run_follow_loop
        from zirmeto.speech_pipeline import process_tracks
        from zirmeto.transcribe_runtime import runtime_identity
        from zirmeto.worker_diarization import WarmDiarizer

        model_identity = cohere_identity(MODEL_TAG, runtime_identity(runtime_path))
        model = pending.result()
    reader = StdinLineReader(sys.stdin)
    prefix_store = {}
    diarization_store = {}
    warm_diarizer = WarmDiarizer()
    try:
        emit("ready", pid=os.getpid(), model=MODEL_TAG, modelIdentity=model_identity, version=model.version)
        while line := reader.readline():
            message = json.loads(line)
            msg_type = message.get("type")
            if msg_type == "quit":
                return 0
            if msg_type in ("follow", "pipeline"):
                configure_job(model, message, prefix_store)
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
            tracks = message.get("tracks")
            if msg_type != "pipeline" or not isinstance(tracks, list) or not 1 <= len(tracks) <= 64:
                raise ValueError("Expected one to 64 capture tracks")
            if any(
                not isinstance(t, dict) or not isinstance(t.get("id"), str) or not isinstance(t.get("path"), str)
                for t in tracks
            ):
                raise ValueError("Invalid capture track")
            from zirmeto.worker_diarization import complete, estimate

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
                        cohere_final=True,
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
            emit("complete", model=MODEL_TAG, **summary)
            if message.get("keepForVoices"):
                model.close()
                model = None
                followup_line = reader.readline()
                if followup_line:
                    followup = json.loads(followup_line)
                    if followup.get("type") == "voiceprints":
                        from zirmeto.worker_voices import request

                        request(followup, emit)
                    elif followup.get("type") != "quit":
                        raise ValueError("Expected voiceprint request")
                return 0
        return 0
    finally:
        close_diarization_store(diarization_store)
        warm_diarizer.close()
        reader.close()
        if model is not None:
            model.close()


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from zirmeto.inference_gate import speech_priority

    try:
        with speech_priority():
            sys.exit(main(*sys.argv[1:]))
    except Exception as error:
        emit("error", message=str(error))
        sys.exit(1)
