#!/usr/bin/env python3
"""Offline D119 reference. Fixture token costs stand in for the pinned tokenizer."""
import hashlib
import json
import math
from fractions import Fraction
from itertools import groupby
from pathlib import Path

ASCII_SPACE = " \t\r\n\v\f"


def chunk(items, token_count):
    passages = []

    def fits(words):
        return len(words) <= 120 and token_count(" ".join(w["text"] for w in words)) <= 512

    def emit(speaker, words):
        passages.append({
            "speaker": speaker,
            "turns": list(dict.fromkeys(w["turn"] for w in words)),
            "positions": [w["index"] for w in words],
            "text": " ".join(w["text"] for w in words),
            "start": min(w["start"] for w in words),
            "end": max(w["end"] for w in words),
            "dense": fits(words),
        })

    def partition(speaker, words):
        first = 0
        while first < len(words):
            stop = first
            boundary = None
            while stop < len(words) and fits(words[first:stop + 1]):
                stop += 1
                if stop < len(words) and (words[stop-1]["text"].endswith(tuple(".!?。！？"))
                        or words[stop]["start"] - words[stop-1]["end"] >= 2000):
                    boundary = stop
            cut = len(words) if stop == len(words) else boundary or max(stop, first + 1)
            emit(speaker, words[first:cut])
            first = cut

    for speaker, run in groupby(enumerate(items or []), key=lambda pair: pair[1]["speaker"]):
        words = []
        turn_id = None
        end = None
        for index, item in run:
            if turn_id is None:
                turn_id = index
            text = item["text"].strip(ASCII_SPACE)
            if not text:
                continue
            start = item["startMs"]
            if end is not None and start - end > 2000:
                partition(speaker, words)
                words = []
                end = None
            words.append(dict(text=text, start=start, end=item["endMs"], index=index, turn=turn_id))
            end = item["endMs"] if end is None else max(end, item["endMs"])
        partition(speaker, words)
    return passages


def quantize(row):
    if len(row) != 768 or not all(map(math.isfinite, row)):
        return None
    prefix = row[:256]
    peak = max(map(abs, prefix))
    if not peak:
        return None
    return [int(math.copysign(math.floor(127 * abs(x) / peak + 0.5), x))
            for x in prefix]


def cosine(a, b):
    dot = sum(x*y for x, y in zip(a, b))
    return dot / math.sqrt(sum(x*x for x in a) * sum(y*y for y in b))


def resolved_speakers(meeting):
    # D24: replay valid merges in order, then flatten each chain once.
    parents = {s["id"]: s["id"] for s in meeting["speakers"]}

    def resolve(speaker):
        while speaker != parents[speaker]:
            parents[speaker] = parents[parents[speaker]]
            speaker = parents[speaker]
        return speaker

    for merge in meeting.get("speakerMerges", []):
        source, target = merge["from"], merge["into"]
        if source in parents and target in parents and source == resolve(source):
            parents[source] = resolve(target)
    return {speaker: resolve(speaker) for speaker in parents}


def search(rows, query, filters, meetings):
    if not query.strip(ASCII_SPACE):
        return []
    resolved = {rid: resolved_speakers(m) for rid, m in meetings.items()}
    background = {rid: {s["id"] for s in m["speakers"] if s.get("background")}
                  for rid, m in meetings.items()}

    def eligible(row):
        if not row["visible"]:
            return False
        rid = row["recording_id"]
        speaker = resolved[rid].get(row["speaker"], row["speaker"])
        return (speaker not in background[rid]
                and ("speaker" not in filters or filters["speaker"] == {"recording_id": rid, "id": speaker})
                and ("recording_id" not in filters or rid == filters["recording_id"])
                and ("date_from" not in filters or row["date"] and row["date"] >= filters["date_from"])
                and ("date_to" not in filters or row["date"] and row["date"] <= filters["date_to"]))

    scores = {}
    candidates = [r for r in rows if eligible(r)]
    for channel in ("lexical", "dense"):
        ranked = sorted((r for r in candidates if r[channel] is not None),
                        key=lambda r: (-r[channel], r["recording_id"], r["ordinal"]))
        for rank, row in enumerate(ranked, 1):
            key = row["recording_id"], row["ordinal"]
            scores[key] = scores.get(key, 0) + Fraction(1, 60 + rank)
    return [[*key, str(scores[key])] for key in sorted(scores, key=lambda k: (-scores[k], k))]


def embed_key(fields):
    return hashlib.sha256("\n".join(fields).encode()).hexdigest()


def verify():
    data = json.loads(Path(__file__).with_name("cases.json").read_text())
    for case in data["chunking"]:
        def tokens(text):
            return 2 + case["prefixCost"] + sum(case["wordCosts"].get(w, 1) for w in text.split(" "))
        actual = chunk(case["items"], tokens)
        if actual != case["expected"]:
            raise ValueError(f"{case['name']}: got {actual}")
    for case in data["vectors"]:
        # Sparse fixtures specify nonzero components by zero-based index.
        row = [0.0] * 768
        for index, value in case["input"].items():
            row[int(index)] = value
        codes = quantize(row)
        actual = None if codes is None else {str(i): x for i, x in enumerate(codes) if x}
        if actual != case["codes"] or (codes is not None and len(codes) != 256):
            raise ValueError(f"quantization: {actual}")
    for case in data["cosines"]:
        def expand(runs):
            values = [x for x, n in runs for _ in range(n)]
            if len(values) != 256:
                raise ValueError("invalid code vector")
            return values
        if not math.isclose(cosine(expand(case["a"]), expand(case["b"])), case["score"],
                            rel_tol=0, abs_tol=1e-12):
            raise ValueError(f"cosine: {case}")
    for case in data["queries"]:
        if search(data["rows"], case["query"], case["filters"], data["meetings"][case.get("snapshot", "current")]) != case["expected"]:
            raise ValueError(f"search: {case}")
    for case in data["keys"]:
        if embed_key(case["fields"]) != case["digest"]:
            raise ValueError(f"EmbedKey: {case}")


if __name__ == "__main__":
    verify()
    print("Semantic search vectors passed.")
