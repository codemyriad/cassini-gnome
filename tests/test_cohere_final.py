# SPDX-License-Identifier: GPL-3.0-or-later
"""Portable policy vectors and live-independent publication of the final result."""

import json
from pathlib import Path

import pytest

from cassini_talk.cohere_language import Evidence


VECTORS = json.loads(
    (Path(__file__).parent / "ux/transcription-parity/formatting-and-language-vectors.json").read_bytes()
)


@pytest.mark.parametrize("case", VECTORS["lidEndToEndCases"])
def test_label(case):
    pytest.importorskip("numpy")
    for reverse in [False, True]:
        e = Evidence()
        for track, text in sorted(enumerate(case["tracks"]), reverse=reverse):
            for token in text.split():
                e.add(track, [dict(text=token)])
        assert e.finish() == case["expectedLabel"]


def test_damaged_label_model_does_not_discard_words(monkeypatch):
    import cassini_talk.cohere_language as lid

    def corrupt():
        raise ValueError("bad model hash")

    lid.classifier.cache_clear()
    monkeypatch.setattr(lid, "_Classifier", corrupt)
    try:
        e = Evidence()
        e.add(0, [dict(text="Buongiorno a tutti oggi parliamo della nostra prossima riunione")])
        assert e.finish() == "und"
    finally:
        lid.classifier.cache_clear()
