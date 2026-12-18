#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Benchmark local PCM16 WAVs without recording paths or transcripts. See docs/cohere-final.md."""

import argparse
import hashlib
import json
import os
import resource
import shutil
import tempfile
import time
import wave
from contextlib import closing
from pathlib import Path

from zirmeto import cohere_model
from zirmeto.cohere import CohereTranscribe
from zirmeto.file_checks import regular_input
from zirmeto.model_download import ModelStore, user_agent
from zirmeto.model_manifest import NOTICE, RECEIPT
from zirmeto.speech_models import SpeechModels
from zirmeto.speech_threads import background_worker_priority, cohere_threads
from zirmeto.transcribe_runtime import runtime_identity


def elapsed(start):
    return round((time.monotonic() - start) * 1000, 3)


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def read_pcm(path):
    import numpy as np

    with wave.open(str(path), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 16000):
            raise ValueError("Expected 16 kHz mono PCM16")
        return np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32) / 32768


def direct(args, report):
    background_worker_priority()
    clips = [read_pcm(path) for path in args.audio]
    report["samples"] = [len(samples) for samples in clips]
    start = time.monotonic()
    with closing(CohereTranscribe(args.model)) as model:
        report["loadMs"] = elapsed(start)
        model.transcript_style = args.style
        for _ in range(args.runs):
            rows = []
            for samples in clips:
                start = time.monotonic()
                cpu = time.process_time()
                result = model.transcribe(samples)
                cpu_ms = round((time.process_time() - cpu) * 1000, 3)
                rows.append(
                    dict(ms=elapsed(start), cpuMs=cpu_ms, words=len(result["words"]), sha256=fingerprint(result))
                )
            report["runs"].append(rows)


def prepare_worker_store(model, root):
    """Authenticate the supplied weights once, outside the installed-model timing."""
    source = cohere_model.resolve_gguf_path(model)
    os.environ["XDG_DATA_HOME"] = str(root.resolve())
    os.environ.pop("ZIRMETO_COHERE_MODEL", None)
    store = ModelStore(user_agent=user_agent("benchmark", "source"))
    directory = cohere_model.model_path(store.root)
    directory.mkdir(parents=True)
    target = directory / cohere_model.GGUF_FILENAME
    size, sha, _ = cohere_model.FILES[target.name]
    with regular_input(source) as stream:
        if os.fstat(stream.fileno()).st_size != size:
            raise ValueError("Unexpected benchmark model size")
        try:
            os.link(source, target, follow_symlinks=False)
        except OSError:
            # The input may be on another filesystem or mounted read-only.
            with target.open("xb") as output:
                shutil.copyfileobj(stream, output)
    cohere_model.verify_model(target)
    notice = f"{cohere_model.PIN['name']} ({cohere_model.PIN['license']}) – temporary benchmark".encode()
    receipt = dict(
        id=cohere_model.MODEL_ID,
        source_sha256=cohere_model.REVISION,
        name=cohere_model.PIN["name"],
        license=cohere_model.PIN["license"],
        files=[dict(path=target.name, size=size, sha256=sha)],
        notice_size=len(notice),
        notice_sha256=hashlib.sha256(notice).hexdigest(),
    )
    (store.root / "NOTICE.txt").write_bytes(notice)
    (directory / NOTICE).write_bytes(notice)
    (directory / RECEIPT).write_text(json.dumps(receipt))
    return store


def worker(args, report, root):
    store = prepare_worker_store(args.model, root)
    tracks = [dict(id=str(i), path=str(path.absolute()), offsetMs=0) for i, path in enumerate(args.audio)]
    start = time.monotonic()
    with closing(
        SpeechModels(
            cohere_model.MODEL_ID,
            lambda _: None,
            lambda: None,
            store=store,
            parakeet_available=lambda: False,
        )
    ) as models:
        models.wait_inspected()
        report["inspectMs"] = elapsed(start)
        for _ in range(args.runs):
            events = []
            cpu = child_cpu()
            start = time.monotonic()

            def progress(event, events=events):
                if event["type"] == "progress":
                    events.append(
                        {key: event[key] for key in ("trackId", "words", "language", "segment", "inputSha256")}
                    )

            client = models.start_cohere(args.bundle.absolute(), register=lambda _: None)
            if client is None:
                raise RuntimeError("Cohere not ready. Check runtime, model and Silero bundle.")
            with closing(client):
                ready = elapsed(start)
                client.transcript_style = args.style
                result = client.process_tracks(tracks, progress)
                total = elapsed(start)
            # Child CPU accounting becomes available after close has waited for the worker.
            worker_cpu_ms = round((child_cpu() - cpu) * 1000, 3)
            output = [events, result["cohereFinal"], result["language"]]
            report["runs"].append(
                dict(
                    readyMs=ready,
                    ms=total,
                    workerCpuMs=worker_cpu_ms,
                    words=sum(len(e["words"]) for e in events),
                    sha256=fingerprint(output),
                )
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", nargs="+", type=Path)
    parser.add_argument("--model", type=Path, default=cohere_model.model_path())
    parser.add_argument("--bundle", type=Path, help="Measure the full worker with this Whistle/Silero bundle")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--style", choices=("clean", "verbatim"), default="clean")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    os.environ.pop("GGML_BACKEND_PATH", None)
    report = dict(
        model=cohere_model.REVISION,
        runtime=runtime_identity(),
        threads=cohere_threads(),
        mode="worker" if args.bundle else "direct",
        style=args.style,
        runs=[],
    )
    if args.bundle:
        cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache, prefix="zirmeto-benchmark-") as root:
            worker(args, report, Path(root))
    else:
        direct(args, report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
