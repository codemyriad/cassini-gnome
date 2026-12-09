#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Paired cold-finalizer replay on local public reference WAV + JSON pairs; no provider calls."""

import argparse
import hashlib
import json
import time
import unicodedata
from pathlib import Path

from cassini_talk.cohere import CohereTranscribe
from cassini_talk.cohere_final import DEFAULT, PROFILE
from cassini_talk.cohere_model import model_path
from cassini_talk.speech_pipeline import SpeechDetector, process_tracks


def tokens(text):
    s = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    return "".join(c if c.isalnum() or c == "'" else " " for c in s).split()


def errors(ref, hyp):
    last = list(range(len(hyp) + 1))
    for i, a in enumerate(ref, 1):
        cur = [i]
        for j, b in enumerate(hyp, 1):
            cur.append(min(cur[-1] + 1, last[j] + 1, last[j - 1] + (a != b)))
        last = cur
    return last[-1]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--vad", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("corpora", type=Path, nargs="+")
    args = p.parse_args()
    model = CohereTranscribe(model_path(), n_threads=3)
    detector = SpeechDetector(args.vad)
    try:
        for corpus in args.corpora:
            out = args.output / corpus.resolve().parent.name / corpus.name
            out.mkdir(parents=True, exist_ok=True)
            for path in sorted(corpus.glob("*.json")):
                dest = out / path.name
                if dest.exists():
                    continue
                meta = json.loads(path.read_bytes())
                ref = tokens(
                    meta["reference"]
                    if "reference" in meta
                    else " ".join(w["text"] for w in sorted(meta["words"], key=lambda w: w["time"]))
                )
                scores = {}
                # Balance order to avoid giving either strategy all warmed filesystem reads.
                first = bool(hashlib.sha256(path.name.encode()).digest()[0] % 2)
                for final in (first, not first):
                    words = []

                    def observe(kind, output=words, **v):
                        if kind == "progress":
                            output.extend(w["text"] for w in v["words"])

                    before = time.monotonic()
                    summary = process_tracks(
                        model,
                        [dict(id="track", path=str(path.with_suffix(".wav")), offsetMs=0)],
                        None,
                        observe,
                        detector=detector,
                        cohere_profile=PROFILE if final else DEFAULT,
                    )
                    sec = time.monotonic() - before
                    scores["v1" if final else "baseline"] = dict(
                        seconds=sec,
                        errors=errors(ref, tokens(" ".join(words))),
                        segments=summary["segments"],
                        **summary.get("cohereFinal", {}),
                    )
                dest.write_text(json.dumps(dict(source=meta["source"], ref=len(ref), scores=scores)))
    finally:
        model.close()


if __name__ == "__main__":
    main()
