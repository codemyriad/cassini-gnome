# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline final-text language label. A narrow reader for one hash-pinned fastText model.

This is NOT a generic deserializer: only the exact bundled weights are accepted.
The 16-D embeddings, pruned character buckets and Huffman tree are the public
lid.176.ftz model's, not a local corpus-derived language prior. No OS locale,
optional host executable or language hint enters the prediction.
"""

import hashlib
import logging
import math
import struct
from functools import lru_cache
from pathlib import Path

PIN = "8f3472cfe8738a7b6099e8e999c3cbfae0dcd15696aac7d7738a8039db603e83"
BLOCK = 32


def _hash(data):
    value = 2166136261
    for b in data:
        value = ((value ^ (b if b < 128 else b - 256)) * 16777619) & 0xFFFFFFFF
    return value


class _Classifier:
    def __init__(self):
        import numpy as np

        blob = Path(__file__).with_name("lid.176.ftz").read_bytes()
        if hashlib.sha256(blob).hexdigest() != PIN:
            raise ValueError("Unexpected fastText language model")
        # v12 header + training args = 64 bytes. All serialized numbers little-endian.
        size, nwords, nlabels, _, prune = struct.unpack_from("<3i2q", blob, 64)
        off = 92
        self.vocab = {}
        self.labels, counts = [], []
        for i in range(size):
            end = blob.index(0, off)
            token = blob[off:end]
            (count,) = struct.unpack_from("<q", blob, end + 1)
            off = end + 10
            if i < nwords:
                self.vocab[token] = i
            else:
                self.labels.append(token.decode("ascii").removeprefix("__label__"))
                counts.append(count)
        self.buckets = {a: nwords + b for a, b in struct.iter_unpack("<ii", blob[off : off + 8 * prune])}
        off += 8 * prune
        # Quant input, qnorm, 50k rows of 8 PQ codes, each centroid a pair of floats.
        _, _, rows, dim, nbytes = struct.unpack_from("<BBqqi", blob, off)
        off += 22
        codes = np.frombuffer(blob, "u1", nbytes, off).reshape(rows, 8)
        off += nbytes + 16
        centroids = np.frombuffer(blob, "<f4", dim * 256, off).reshape(8, 256, 2)
        off += dim * 256 * 4
        norms = np.frombuffer(blob, "u1", rows, off)
        off += rows + 16
        scale = np.frombuffer(blob, "<f4", 256, off)[norms]
        self.embeddings = centroids[np.arange(8), codes].reshape(rows, dim) * scale[:, None]
        off += 256 * 4 + 1 + 16  # norm centroids, unquantized output flag and matrix shape
        self.output = np.frombuffer(blob, "<f4", nlabels * dim, off).reshape(nlabels, dim)
        self.tree = []
        leaf, node = nlabels - 1, nlabels
        for _ in range(nlabels - 1):
            pair = []
            for _ in range(2):
                if leaf >= 0 and (node >= len(counts) or counts[leaf] < counts[node]):
                    pair.append(leaf)
                    leaf -= 1
                else:
                    pair.append(node)
                    node += 1
            self.tree.append(pair)
            counts.append(counts[pair[0]] + counts[pair[1]])

    def features(self, token):
        b = token.encode("utf8")
        if b in self.vocab:
            yield self.vocab[b]
        if token == "</s>":
            return
        marked = "<" + token + ">"
        for i in range(len(marked)):
            for n in range(2, min(len(marked) - i, 4) + 1):
                idx = self.buckets.get(_hash(marked[i : i + n].encode("utf8")) % 2000000)
                if idx is not None:
                    yield idx

    def label(self, words):
        ids = [idx for w in (*words, "</s>") for idx in self.features(w)]
        # Only a single path can have >=0.8 posterior. Avoid a 176-language softmax.
        hidden = self.embeddings[ids].sum(axis=0, dtype="float64") / len(ids)
        n = len(self.labels)
        node, probability = 2 * n - 2, 1.0
        while node >= n:
            row = self.output[node - n]
            logit = sum(float(a) * float(b) for a, b in zip(row, hidden, strict=True))
            probability /= 1.0 + math.exp(-abs(logit))
            if probability < 0.8:
                return None
            node = self.tree[node - n][int(logit >= 0)]
        return self.labels[node]


@lru_cache(maxsize=1)
def classifier():
    try:
        return _Classifier()
    except (OSError, ValueError):
        # Metadata must never cost a user the transcribed words (broken install).
        logging.getLogger(__name__).exception("Offline text language model unavailable")
        return None


class Evidence:
    """Independent per-track blocks; order of interleaving tracks is irrelevant."""

    def __init__(self):
        self.pending = {}
        self.labels = set()

    def _vote(self, block):
        if len(block) >= 4 and len(self.labels) < 2 and (model := classifier()) and (code := model.label(block)):
            self.labels.add(code)

    def add(self, track, words):
        if len(self.labels) >= 2:
            return
        block = self.pending.setdefault(track, [])
        for word in words:
            for token in word["text"].split():
                if len(token) > 128 or token.startswith("__label__") or token == "</s>":
                    continue
                block.append(token)
                if len(block) == BLOCK:
                    self._vote(block)
                    block.clear()

    def finish(self):
        for block in self.pending.values():
            self._vote(block)
        return next(iter(self.labels)) if len(self.labels) == 1 else "und"
