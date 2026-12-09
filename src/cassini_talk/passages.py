# SPDX-License-Identifier: GPL-3.0-or-later
"""D119 retrieval primitives. Positions always refer to the original flat word array."""

import hashlib
from dataclasses import dataclass
from fractions import Fraction
from itertools import groupby

SPACE = " \t\r\n\v\f"
PASSAGE_PREFIX = "title: none | text: "
QUERY_PREFIX = "task: search result | query: "


@dataclass(frozen=True)
class Passage:
    speaker: str
    turn_id: int
    positions: tuple
    text: str
    start_ms: int
    end_ms: int
    dense: bool


def chunks(words, count=None):
    """The lexical projection is provisional until the installed tokenizer is available."""

    def partition(group, speaker, turn_id):
        first = 0
        while first < len(group):
            stop = min(first + 120, len(group))

            def joined(end, first=first):
                return " ".join(text for _, _, text in group[first:end])

            # Count the actual prompted string, including BPE merges at word boundaries.
            if count and count(joined(stop)) > 512:
                stop = first
                while stop < min(first + 120, len(group)) and count(joined(stop + 1)) <= 512:
                    stop += 1
            fits = stop > first
            if not fits:
                stop = first + 1
            elif stop < len(group):
                for cut in range(stop, first, -1):
                    _, word, text = group[cut - 1]
                    if text.endswith(tuple(".!?。！？")) or group[cut][1].start_ms - word.end_ms >= 2000:
                        stop = cut
                        break
            section = group[first:stop]
            yield Passage(
                speaker,
                turn_id,
                tuple(i for i, _, _ in section),
                joined(stop),
                min(w.start_ms for _, w, _ in section),
                max(w.end_ms for _, w, _ in section),
                fits,
            )
            first = stop

    for speaker, items in groupby(enumerate(words), lambda pair: pair[1].speaker):
        group = []
        end = turn_id = None
        for i, word in items:
            if turn_id is None:
                turn_id = i
            text = word.text.strip(SPACE)
            if not text:
                continue
            if end is not None and word.start_ms - end > 2000:
                yield from partition(group, speaker, turn_id)
                group = []
                end = None
            group.append((i, word, text))
            end = word.end_ms if end is None else max(end, word.end_ms)
        yield from partition(group, speaker, turn_id)


def embed_key(payload, revision, chunker="turn-1", recipe="r2"):
    return hashlib.sha256("\n".join((payload, revision, chunker, recipe)).encode()).hexdigest()


def quantize(row):
    import numpy as np

    row = np.asarray(row, dtype=np.float64)
    if row.shape != (768,) or not np.isfinite(row).all():
        return None
    prefix = row[:256]
    peak = np.abs(prefix).max()
    if not peak:
        return None
    return (np.sign(prefix) * np.floor(np.abs(prefix) * 127 / peak + 0.5)).astype("int8").tobytes()


def cosines(codes, query):
    import numpy as np

    # int8 products fit int16; NumPy SIMD multiplication and int32 reductions
    # keep the signed dot exact even when every component is ±127.
    matrix = np.frombuffer(codes, dtype=np.int8).reshape(-1, 256).astype(np.int16)
    q = np.frombuffer(query, dtype=np.int8).astype(np.int16)
    dot = (matrix * q).sum(axis=1, dtype=np.int32)
    norms = (matrix * matrix).sum(axis=1, dtype=np.int32).astype(np.float64)
    return dot / np.sqrt(norms * (q * q).sum(dtype=np.int32))


def fuse(*channels):
    scores = {}
    for ranked in channels:
        for rank, identity in enumerate(ranked, 1):
            scores[identity] = scores.get(identity, 0) + Fraction(1, 60 + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))
