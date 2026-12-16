# SPDX-License-Identifier: GPL-3.0-or-later
"""Pinned desktop EmbeddingGemma. Only the short-lived child imports ONNX Runtime."""

import importlib.util
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from threading import Lock

from .model_download import ModelStore, installed_packaging, user_agent
from .passages import PASSAGE_PREFIX, QUERY_PREFIX

MODEL_ID = "embeddinggemma-2-text-int8"
PIN = json.loads(Path(__file__).with_name("models.json").read_bytes())["models"][MODEL_ID]
REVISION = PIN["source_sha256"]
FILES = {name: (p["size"], p["sha256"], p["downloadBytes"]) for name, p in PIN["files"].items()}
DECODED_FILES = {name: (size, sha) for name, (size, sha, _) in FILES.items()}
DOWNLOAD_BYTES = sum(p[2] for p in FILES.values())
INSTALLED_BYTES = sum(p[0] for p in FILES.values())


def available():
    from .whistle_worker import onnxruntime_dir

    return importlib.util.find_spec("sentencepiece") is not None and (
        onnxruntime_dir() is not None or importlib.util.find_spec("onnxruntime") is not None
    )


def check_manifest(model):
    if (model.id, model.source_sha256, model.license) != (MODEL_ID, REVISION, PIN["license"]):
        raise ValueError("Unexpected embedding model revision or license")
    actual = {
        f.path: (
            f.artifact.uncompressed_size,
            f.artifact.uncompressed_sha256,
            f.artifact.size,
            f.artifact.sha256,
            f.artifact.url,
        )
        for f in model.files
    }
    expected = {name: (*FILES[name], p["artifactSHA256"], p["url"]) for name, p in PIN["files"].items()}
    if actual != expected or len(model.files) != len(expected):
        raise ValueError("Embedding model differs from its desktop pin")
    return model


def install(version):
    if not available():
        raise SystemExit("Install SentencePiece and ONNX Runtime before downloading the search model.")
    store = ModelStore(user_agent=user_agent(version, installed_packaging()))
    manifest = store.fetch_manifest()
    check_manifest(manifest.model(MODEL_ID, REVISION))
    return store.download(MODEL_ID, REVISION, manifest=manifest)


class EmbeddingModel:
    def __init__(self, path, stopped):
        import sentencepiece

        self.path = path
        self.stopped = stopped
        self._lock = Lock()
        self._child = None
        self._cancelled = False
        self.tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(path / "tokenizer.model"))

    def ids(self, text, *, query=False):
        prefix = QUERY_PREFIX if query else PASSAGE_PREFIX
        return [2, *self.tokenizer.encode(prefix + text, out_type=int), 1]

    def count(self, text):
        return len(self.ids(text))

    def encode(self, sequences):
        from .whistle_worker import PRIVACY

        with self._lock:
            if self._cancelled or self.stopped.is_set():
                return None
            child = subprocess.Popen(
                [sys.executable, "-I", str(Path(__file__).with_name("embedding_worker.py")), str(self.path)],
                env={**os.environ, **PRIVACY},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self._child = child
        try:
            stdout, _ = child.communicate(json.dumps(sequences), timeout=120)
        finally:
            with self._lock:
                self._child = None
                if child.poll() is None:
                    child.kill()
            child.wait()
        if child.returncode:
            if child.returncode != 75 and not self.stopped.is_set():
                logging.getLogger(__name__).warning("Embedding worker exited with status %d", child.returncode)
            return None
        return [bytes.fromhex(code) if code else None for code in json.loads(stdout)]

    def cancel(self):
        with self._lock:
            self._cancelled = True
            if self._child is not None:
                self._child.kill()
