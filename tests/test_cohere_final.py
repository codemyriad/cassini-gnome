# SPDX-License-Identifier: GPL-3.0-or-later
"""Portable policy vectors and live-independent publication of the final result."""

import json
from pathlib import Path

import pytest

from cassini_talk import cohere_final as final
from cassini_talk.cohere_language import Evidence

VECTORS = json.loads((Path(__file__).parent / "ux/transcription-parity/cohere-final-v1/policy.json").read_bytes())


def spans(pairs):
    return [dict(startSample=a, endSample=b) for a, b in pairs]


@pytest.mark.parametrize("case", VECTORS["groups"], ids=lambda c: c["name"])
def test_groups(case):
    assert VECTORS["profile"] == final.PROFILE
    track = dict(ownershipWindows=case.get("ownershipWindows"), spans=[{}, {}] if case.get("multiFile") else [])
    assert [
        len(g) for g in final.groups(spans(case["spans"]), track, case.get("presence"), case.get("offsetMs", 0))
    ] == case["lengths"]


@pytest.mark.parametrize("case", VECTORS["candidate"]["cases"], ids=lambda c: c["name"])
def test_candidate(case):
    c = VECTORS["candidate"]
    words = [dict(startMs=a, endMs=b, text=t) for a, b, t in case["words"]]
    assert final.accept(words, spans(c["spans"]), c["offsetMs"]) == case["accept"]


def test_repetition_and_rate():
    parts = spans([(0, 16000), (24000, 40000)])

    def ok(tokens):
        return final.accept([dict(startMs=0, endMs=100, text=s) for s in tokens], parts, 0)

    assert ok(["no"] * 7) and not ok(["no"] * 8)
    assert ok(["a", "b"] * 3) and not ok(["a", "b"] * 4)
    assert ok(range(20)) and not ok(range(21))


@pytest.mark.parametrize("case", VECTORS["language"])
def test_label(case):
    pytest.importorskip("numpy")
    for reverse in [False, True]:
        e = Evidence()
        for track, text in sorted(enumerate(case["tracks"]), reverse=reverse):
            for token in text.split():
                e.add(track, [dict(text=token)])
        assert e.finish() == case["label"]


def test_pinned_audio_reference(tmp_path):
    """Opt-in native integration: no download and no replacement of the expected output."""
    import hashlib
    import os

    if not (vad := os.environ.get("CASSINI_TEST_COHERE_FINAL_VAD")):
        pytest.skip("set CASSINI_TEST_COHERE_FINAL_VAD and install the pinned local decoder to run")
    from cassini_talk.cohere import CohereTranscribe
    from cassini_talk.cohere_model import MODEL_TAG, model_path
    from cassini_talk.speech_pipeline import process_tracks
    from cassini_talk.transcript_publish import TranscriptPublisher

    folder = Path(__file__).parent / "ux/transcription-parity/cohere-final-v1"
    expected = json.loads((folder / "italian-final.json").read_bytes())
    audio = folder / "italian.wav"
    assert hashlib.sha256(audio.read_bytes()).hexdigest() == expected["wavSha256"]
    assert hashlib.sha256(Path(vad).read_bytes()).hexdigest() == expected["vadSha256"]
    assert expected["model"] == MODEL_TAG
    publisher = TranscriptPublisher(tmp_path)
    groups = []

    def observe(kind, **v):
        if kind == "progress":
            segment = v["segment"]
            groups.append([segment["startSample"], segment["endSample"], segment["reason"]])
            publisher.add(v["words"], "source", 0, v["language"])

    model = CohereTranscribe(model_path())
    try:
        summary = process_tracks(
            model, [dict(id="track", path=str(audio), offsetMs=0)], vad, observe, cohere_profile=final.PROFILE
        )
    finally:
        model.close()
    publisher.final_language(summary["language"])
    publisher.flush(force=True, complete=True)
    assert (
        groups == expected["segments"]
        and json.loads((tmp_path / "transcript.json").read_bytes()) == expected["transcript"]
    )


def test_ownership_on_individual_file_prevents_merge():
    parts = spans([(0, 16000), (24000, 40000)])
    track = dict(spans=[dict(file="mic.wav", ownershipWindows=[[0, 1000], [1500, None]])])
    assert list(final.groups(parts, track, None, 0)) == [[parts[0]], [parts[1]]]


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
