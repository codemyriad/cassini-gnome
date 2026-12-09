#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Write a final transcript to stdout for one local PCM16 WAV. No capture, cache, or upload."""

import argparse
import tempfile
from pathlib import Path

from cassini_talk.cohere import CohereTranscribe
from cassini_talk.cohere_final import DEFAULT, PROFILES
from cassini_talk.cohere_model import model_path
from cassini_talk.speech_pipeline import process_tracks
from cassini_talk.transcript_publish import TranscriptPublisher


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("audio", type=Path)
    p.add_argument("--profile", choices=PROFILES, default=DEFAULT)
    p.add_argument("--vad", type=Path, required=True)
    args = p.parse_args()
    model = CohereTranscribe(model_path())
    try:
        with tempfile.TemporaryDirectory() as out:
            publisher = TranscriptPublisher(Path(out))

            def observe(kind, **v):
                if kind == "progress":
                    publisher.add(v["words"], "source", 0, v["language"])

            result = process_tracks(
                model,
                [dict(id="track", path=str(args.audio), offsetMs=0)],
                args.vad,
                observe,
                cohere_profile=args.profile,
            )
            publisher.final_language(result["language"])
            publisher.flush(force=True, complete=True)
            print((Path(out) / "transcript.json").read_text(), end="")
    finally:
        model.close()


if __name__ == "__main__":
    main()
