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

MODEL = "embeddinggemma-2-text-int8"
REVISION = "89cef0454bc6e723f9f7fc53df0e2c881ba672fd00d8678c02d677f0b1ebee2c"
FILES = {
    "model_quantized.onnx": (495165, "d06edd601f851c633a2519304cbeb8dc6170d7ceb61b436625c17fb9b6e74953"),
    "model_quantized.onnx_data": (313724928, "278a7ff1248c3618e4bd11a607fc54f7bdc7778854230f3956d3f86bd9db4f3b"),
    "tokenizer.model": (4689013, "e594c8a90eb08d8bda498ff4747977dc827ae0c3c56b5c0d41a605a22d02ef03"),
}


def install(version):
    if importlib.util.find_spec("sentencepiece") is None:
        raise SystemExit("Install the Python SentencePiece binding before downloading the search model.")
    store = ModelStore(user_agent=user_agent(version, installed_packaging()))
    manifest = store.fetch_manifest()
    model = manifest.model(MODEL, REVISION)
    if {f.path: (f.artifact.uncompressed_size, f.artifact.uncompressed_sha256) for f in model.files} != FILES:
        raise ValueError("Embedding model differs from its desktop pin")
    return store.download(MODEL, REVISION, manifest=manifest)


class EmbeddingModel:
    def __init__(self, path):
        import sentencepiece

        self.path = path
        self._session = Lock()
        self.tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(path / "tokenizer.model"))

    def ids(self, text, *, query=False):
        prefix = QUERY_PREFIX if query else PASSAGE_PREFIX
        return [2, *self.tokenizer.encode(prefix + text, out_type=int), 1]

    def count(self, text):
        return len(self.ids(text))

    def encode(self, sequences):
        from .whistle_worker import PRIVACY

        with self._session:
            result = subprocess.run(
                [sys.executable, "-I", str(Path(__file__).with_name("embedding_worker.py")), str(self.path)],
                env={**os.environ, **PRIVACY},
                input=json.dumps(sequences),
                capture_output=True,
                text=True,
                timeout=120,
            )
        if result.returncode:
            if result.returncode != 75:
                logging.getLogger(__name__).warning("Embedding worker exited with status %d", result.returncode)
            return None
        return [bytes.fromhex(code) if code else None for code in json.loads(result.stdout)]
