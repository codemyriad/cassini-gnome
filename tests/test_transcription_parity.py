# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1354: GNOME's own code against the shared transcription parity vectors.

zirmeto-ux `contract/TRANSCRIPTION-PARITY.md` (D-1353) pins one final transcript
for the same recording and settings in every Zirmeto app. Its offline vectors
(`vectors/transcription-parity/`, plus the desktop cache vectors of
`vectors/head-start/`) are vendored byte for byte in tests/ux and pinned in
tests/ux/UPSTREAM.json; each case runs here through the GNOME function that
does that stage in production, never through the zirmeto-ux reference:

* Stage 1.4 D56 silent tracks: `silent_tracks.silent` on real WAV files.
* Stage 2.3 SpeechGate: `speech_pipeline.segment_ranges` on scripted Silero
  probabilities.
* Stage 3a/5 Whistle and the `cassini.recognition-cache.v2` cache:
  `recognition_cache.parse/segment_key/lookup/entry`, then
  `speech_pipeline.place_words` and `present_words`.
* Stage 3b Parakeet D16: `parakeet.words_from_tokens` on float32 timings, then
  the same cache entry and placement. (The 28 s window dedup cases are mobile
  `SpeechFeed` only: desktop decodes each SpeechGate span whole, §3.2.)
* Stage 3c Cohere: canonical final profile and SpeechGate spans in `process_tracks`.
* Stage 5/6: `cohere_language.Evidence` blocking and aggregation,
  `transcript.normalize_quote_items` (D47) and `transcript.build_turns`.

No gi at module level (minimal-env job); NumPy only where production needs it.
"""

import hashlib
import json
import struct
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from zirmeto import recognition_cache, silent_tracks
from zirmeto.transcript import normalize_quote_items

UX = Path(__file__).parent / "ux"
PARITY = UX / "transcription-parity"
RATE = 16000


def load(name):
    return json.loads((PARITY / name).read_bytes())


VAD = load("vad-and-silence-vectors.json")
WHISTLE = load("whistle-policy-vectors.json")
PARAKEET = load("parakeet-policy-vectors.json")
COHERE = load("cohere-policy-vectors.json")
FORMATTING = load("formatting-and-language-vectors.json")
CACHE = json.loads((UX / "head-start/desktop-segment-cache-vectors.json").read_bytes())


def by_id(cases):
    return pytest.mark.parametrize("case", cases, ids=lambda c: c["id"])


def test_vendored_vectors_match_their_manifest():
    sums = dict(reversed(line.split(None, 1)) for line in (PARITY / "SHA256SUMS").read_text().splitlines() if line)
    assert sums, "SHA256SUMS lists the vendored vectors"
    for name, digest in sums.items():
        assert hashlib.sha256((PARITY / name).read_bytes()).hexdigest() == digest, name


# ---------------------------------------------------------------------------
# Stage 1.4: D56 silent tracks, measured on the stored PCM16 files
# ---------------------------------------------------------------------------


def write_span(path, span):
    frame = silent_tracks.frame_samples(span["rate"])
    data = bytearray()
    for run in span["frameRuns"]:
        data += struct.pack(f"<{span['channels']}h", *run["sampleFrame"]) * (frame * run["frames"])
    if span.get("trailingSampleFrames"):
        data += struct.pack(f"<{span['channels']}h", *span["trailingSampleFrame"]) * span["trailingSampleFrames"]
    with wave.open(str(path), "wb") as out:
        out.setnchannels(span["channels"])
        out.setsampwidth(2)
        out.setframerate(span["rate"])
        out.writeframes(bytes(data))
    return SimpleNamespace(path=path, codec="pcm", spans=())


@by_id(VAD["silentTrackD56Cases"])
def test_d56_silent_track_vectors(case, tmp_path):
    spans = [write_span(tmp_path / f"track-{i}.wav", span) for i, span in enumerate(case["spans"])]
    track = SimpleNamespace(path=spans[0].path, spans=spans)
    assert silent_tracks.silent(track) is case["expectedSilent"]


# ---------------------------------------------------------------------------
# Stage 2.3: SpeechGate on scripted per-frame Silero probabilities
# ---------------------------------------------------------------------------


class ScriptedDetector:
    frame_size = 512
    input_stage = "silero-input-hpf-butter2-100hz-v1"

    def __init__(self, probabilities):
        self.probabilities = iter(probabilities)

    def reset(self):
        pass

    def probability(self, frame):
        assert len(frame) == self.frame_size
        return next(self.probabilities)


@by_id(VAD["speechGateCases"])
def test_speech_gate_vectors(case):
    np = pytest.importorskip("numpy")
    from zirmeto.speech_pipeline import SpeechGate, segment_ranges

    probabilities = [run["prob"] for run in case["probRuns"] for _ in range(run["count"])]
    detector = ScriptedDetector(probabilities)
    assert SpeechGate(detector, case["maxSeconds"]).max_samples == SpeechGate(detector).max_samples
    samples = np.zeros(len(probabilities) * 512 + case["tailSamples"], dtype="<f4")
    # Odd-sized chunks: framing must not depend on how the decoder splits the PCM.
    chunks = [samples[i : i + 7919] for i in range(0, len(samples), 7919)]
    assert segment_ranges(None, detector, chunks=chunks) == case["expected"]


# ---------------------------------------------------------------------------
# Stage 3/4: cold vs cached raw output, D55 placement, G11 clamp, D63 presence
# ---------------------------------------------------------------------------


def cold_entry(relative_words, count):
    """What `transcribe_raw` stores for a recogniser that reported these words (seconds)."""
    words = [dict(word=w["text"], start=w["startMs"] / 1000, end=w["endMs"] / 1000) for w in relative_words]
    return recognition_cache.entry(dict(text=" ".join(w["text"] for w in relative_words), words=words), count)


def ownership_presence(offset_ms, ownership, audio_end_ms):
    """GNOME's sessionPresence for a placed track with ownership windows (transcription.session_presence)."""
    if ownership is None:
        return None
    from zirmeto.source_ownership import presence, samples

    found = presence(dict(offsetMs=offset_ms, sampleRate=RATE, frames=audio_end_ms * 16), ownership)
    merged = []
    for start, end in sorted(samples((*found.present, *found.unknown))):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def finalize(case, raw_cache):
    pipeline = pytest.importorskip("zirmeto.speech_pipeline")

    model = case["modelIdentity"]
    entries = recognition_cache.parse(json.dumps(raw_cache).encode(), model) if raw_cache is not None else {}
    presence = ownership_presence(case["offsetMs"], case["ownershipWindows"], case["audioEndMs"])
    assert case["presence"] is None, "track-relative presence is only reached through ownership on GNOME"
    hits = misses = 0
    items = []
    for seg in case["segments"]:
        count = seg["endSample"] - seg["startSample"]
        key = recognition_cache.segment_key(model, seg["pcmF32Sha256"], count)
        raw = recognition_cache.lookup(entries, key, count)
        if raw is None:
            misses += 1
            raw = cold_entry(seg["coldRelativeWords"], count)
        else:
            hits += 1
        segment = dict(startSample=seg["startSample"], endSample=seg["endSample"])
        _value, words, _language = pipeline.place_words(raw, segment, count, case["offsetMs"], case["audioEndMs"])
        items += [dict(w, speaker=case["speaker"]) for w in pipeline.present_words(words, presence)]
    return dict(cacheHits=hits, cacheMisses=misses, items=items)


@by_id(WHISTLE["cases"])
def test_whistle_cold_and_cached_finalization_vectors(case):
    assert finalize(case, case["rawCache"]) == case["expected"]
    assert finalize(case, None)["items"] == case["expectedColdItems"] == case["expected"]["items"]


def pcm_sha256(spec):
    if spec["encoding"] == "f32le-base64":
        import base64

        return hashlib.sha256(base64.b64decode(spec["base64"], validate=True)).hexdigest()
    assert spec["encoding"] == "f32le-patterns"
    samples = [float(v) for item in spec["patterns"] for v in item["values"] * item["repeat"]]
    return hashlib.sha256(struct.pack(f"<{len(samples)}f", *samples)).hexdigest()


@by_id(CACHE["cases"])
def test_desktop_segment_cache_vectors(case):
    query, expected = case["query"], case["expected"]
    digest, count = pcm_sha256(query["pcmSpec"]), query["sampleCount"]
    assert digest == query["pcmF32Sha256"]
    key = recognition_cache.segment_key(query["modelIdentity"], digest, count)
    assert key == expected["derivedKey"]
    entries = recognition_cache.parse(json.dumps(case["cacheDocument"]).encode(), query["modelIdentity"])
    raw = recognition_cache.lookup(entries, key, count)
    assert (raw is not None) is expected["cacheHit"], expected["rejectReason"]
    if raw is None or query["r71Fallback"] is not None:
        return  # R71's energy gate needs the window PCM; tests/test_recognition_fallback.py covers it.
    pipeline = pytest.importorskip("zirmeto.speech_pipeline")
    offset = 0 if query["offsetMs"] is None else query["offsetMs"]
    value, words, language = pipeline.place_words(raw, query["segment"], count, offset, query["audioEndMs"])
    kept = pipeline.present_words(words, query["sessionPresence"])
    final = expected["finalized"]
    assert kept == final["words"] and language == final["language"]
    assert (value["text"] if kept == words else " ".join(w["text"] for w in kept)) == final["text"]


@by_id(PARAKEET["tokenAssemblyCases"])
def test_parakeet_d16_token_assembly_vectors(case):
    pipeline = pytest.importorskip("zirmeto.speech_pipeline")
    from zirmeto.parakeet import words_from_tokens

    def f32(value):  # the engine's c_float arrays
        return struct.unpack("<f", struct.pack("<f", value))[0]

    tokens = case["tokens"]
    words = words_from_tokens(
        [t["token"] for t in tokens], [f32(t["ts"]) for t in tokens], [f32(t["dur"]) for t in tokens]
    )
    # Parakeet.transcribe reports whole ms as seconds; the cache entry rounds them back.
    count = case["audioEndMs"] * 16
    raw = recognition_cache.entry(
        dict(text="", words=[dict(start=w["startMs"] / 1000, end=w["endMs"] / 1000, word=w["text"]) for w in words]),
        count,
    )
    segment = dict(startSample=case["segmentStartSample"], endSample=case["segmentStartSample"] + count)
    _value, placed, _language = pipeline.place_words(raw, segment, count, case["offsetMs"], case["audioEndMs"])
    assert [dict(w, speaker=case["speaker"]) for w in placed] == case["expected"]


# ---------------------------------------------------------------------------
# Stage 3c: Cohere VAD finalization
# ---------------------------------------------------------------------------


@by_id(COHERE["profileSelectionCases"])
def test_cohere_profile_selection_vectors(case, monkeypatch):
    pytest.importorskip("numpy")
    from zirmeto.speech_pipeline import process_tracks

    if case["rawProfile"] is None:
        monkeypatch.delenv("ZIRMETO_COHERE_FINAL_PROFILE", raising=False)
    else:
        monkeypatch.setenv("ZIRMETO_COHERE_FINAL_PROFILE", case["rawProfile"])
    result = process_tracks(
        None, [], None, lambda *a, **k: None, detector=SimpleNamespace(runtime={}), cohere_final=True
    )
    assert result["cohereFinal"]["profile"] == case["expected"]


@by_id(COHERE["spanCases"])
def test_cohere_span_vectors(case, monkeypatch, tmp_path):
    pytest.importorskip("numpy")
    from zirmeto import speech_pipeline as pipeline

    spans = case["spans"]
    path = tmp_path / "source.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, RATE, 0, "NONE", ""))
        stream.writeframes(bytes(2 * max((s["endSample"] for s in spans), default=0)))
    monkeypatch.setattr(pipeline, "segment_ranges_with_prefix", lambda *a, **k: (spans, False))
    calls = []

    def transcribe(samples, **options):
        calls.append(len(samples))
        return dict(text="", words=[], language="und")

    emitted = []

    def observe(kind, **values):
        if kind == "progress":
            segment = values["segment"]
            emitted.append([{k: segment[k] for k in ("startSample", "endSample", "reason")}])

    pipeline.process_tracks(
        SimpleNamespace(transcribe=transcribe),
        [dict(id="track", path=str(path), offsetMs=0)],
        None,
        observe,
        detector=SimpleNamespace(runtime={}),
        cohere_final=True,
    )
    assert emitted == case["expected"]
    assert calls == [s["endSample"] - s["startSample"] for s in spans]


# ---------------------------------------------------------------------------
# Stage 5: offline lid.176.ftz blocking and aggregation (cohere_language.Evidence)
# ---------------------------------------------------------------------------


class ScriptedLabels:
    """Stands in for the fastText reader: records blocks, answers from a script."""

    def __init__(self, answers=()):
        self.blocks = []
        self.answers = iter(answers)

    def label(self, block):
        self.blocks.append(list(block))
        answer = next(self.answers, None)
        return answer["label"] if answer and answer["probability"] >= 0.8 else None


@pytest.fixture
def lid(monkeypatch):
    import zirmeto.cohere_language as module

    real = module.classifier
    real.cache_clear()
    yield module
    real.cache_clear()


@by_id(FORMATTING["lidTokenizationCases"])
def test_lid_tokenization_and_block_vectors(case, lid, monkeypatch):
    labels = ScriptedLabels()
    monkeypatch.setattr(lid, "classifier", lambda: labels)
    evidence = lid.Evidence()
    evidence.add(0, case["words"])
    pending = list(evidence.pending.get(0, []))
    assert [t for block in labels.blocks for t in block] + pending == case["expectedTokens"]
    evidence.finish()
    assert [len(block) for block in labels.blocks] == case["expectedBlockLengths"]


@by_id(FORMATTING["lidAggregationCases"])
def test_lid_aggregation_vectors(case, lid, monkeypatch):
    blocks = case["trackBlockPredictions"]
    if not case["assetAvailable"] or case["assetSha256"] != lid.PIN:
        pytest.importorskip("numpy")
        # The real reader meets a missing or different asset and degrades to "und".
        real = Path.read_bytes

        def read_bytes(path):
            if path.name != "lid.176.ftz":
                return real(path)
            if not case["assetAvailable"]:
                raise FileNotFoundError(path)
            return b"not the pinned model"

        monkeypatch.setattr(Path, "read_bytes", read_bytes)
    else:
        labels = ScriptedLabels(prediction for track in blocks for prediction in track)
        monkeypatch.setattr(lid, "classifier", lambda: labels)
    evidence = lid.Evidence()
    for track, predictions in enumerate(blocks):
        for _ in predictions:
            evidence.add(track, [dict(text=f"t{n}") for n in range(lid.BLOCK)])
    assert evidence.finish() == case["expectedLabel"]


# ---------------------------------------------------------------------------
# Stage 6: write-time D47 quotes and speaker turns
# ---------------------------------------------------------------------------


@by_id(FORMATTING["quoteNormalizationCases"])
def test_d47_quote_normalization_and_turn_vectors(case):
    from zirmeto.portable import Word
    from zirmeto.transcript import build_turns

    items = normalize_quote_items(case["items"])
    assert items == case["expectedItems"]
    turns = build_turns([Word(i["speaker"], i["startMs"], i["endMs"], i["text"], text_is_stored=True) for i in items])
    summary = [
        dict(speaker=t.speaker, startMs=t.start_ms, endMs=t.end_ms, wordCount=len(t.words), text=t.text) for t in turns
    ]
    assert summary == case["expectedTurns"]


@by_id(COHERE["styleCases"])
def test_cohere_style(case, tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    from test_cohere import FakeTranscribeAPI

    from zirmeto import cohere, cohere_abi, cohere_model
    from zirmeto.capture_facts import writing_details
    from zirmeto.cohere_worker import configure_job
    from zirmeto.speech_pipeline import transcribe_raw
    from zirmeto.transcription import frozen_style

    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "1")
    pcm = np.fromfile(UX.parent / "whistle/pipeline/pipeline-resampled-16k.f32", dtype="<f4", count=160000)
    api = FakeTranscribeAPI()
    expected = case["expected"]
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps(case["preference"]))
    preference = json.loads(settings.read_text())
    pending = False
    job = {}
    prefixes = {}
    model = cohere.CohereTranscribe(tmp_path / "fake.gguf", verify=False, api=api)
    try:
        for event in case["events"]:
            if event == "upgrade":
                pending = True
            elif event == "restart":
                preference = json.loads(settings.read_text())
            elif event == "choose-clean":
                settings.write_text(json.dumps("clean"))
                preference = "clean"
            elif event in ("live", "batch"):
                assert (
                    cohere_model.show_style_upgrade(cohere_model.MODEL_ID, pending, preference)
                    == expected["showUpgrade"]
                )
                pending = False
                assert not cohere_model.show_style_upgrade(cohere_model.MODEL_ID, pending, preference)
                job = dict(status="running", jobStyle=frozen_style({}, preference or "clean"))
            elif event == "stop":
                job["status"] = "queued"
            elif event == "fallback":
                (tmp_path / recognition_cache.JOURNAL_FILE).unlink()
                prefixes.clear()
                entries = recognition_cache.read(tmp_path / recognition_cache.FILE, COHERE["model"])
                assert recognition_cache.lookup(entries, expected["cacheKey"], len(pcm)) is None
            elif event == "pause":
                job["status"] = "none"
            elif event == "resume":
                model.close()
                model = cohere.CohereTranscribe(tmp_path / "fake.gguf", verify=False, api=api)
                job = json.loads(json.dumps(job))
            if not job or event in ("choose-clean", "pause"):
                continue
            style = frozen_style(job, preference or "clean")
            configure_job(model, dict(transcriptStyle=style), prefixes)
            raw = transcribe_raw(model, pcm)
            assert all(0 <= w["startMs"] <= w["endMs"] <= 10000 for w in raw["relativeWords"])
            assert api.run_calls[-1] == (
                160000,
                cohere_abi.TRANSCRIBE_TIMESTAMPS_WORD,
                None,
                getattr(cohere_abi, expected["decoderStyle"]),
            )
            key = recognition_cache.samples_key(COHERE["model"], pcm, style)
            assert key == expected["cacheKey"]
            recognition_cache.append_journal_entry(tmp_path, COHERE["model"], key, raw)
            entries = recognition_cache.read(tmp_path / recognition_cache.FILE, COHERE["model"])
            assert recognition_cache.lookup(entries, key, len(pcm)) == raw
            facts = dict(transcriptStyle=style, recognitionProfile=cohere_model.FINAL_PROFILE, speakerSeparation={})
            saved = tmp_path / "details.json"
            saved.write_text(json.dumps(writing_details({}, facts)))
            assert json.loads(saved.read_text())["writingDown"] == dict(expected["writingDown"], speakerSeparation={})
        prefixes["track"] = object()
        other = "clean" if style == "verbatim" else "verbatim"
        if "choose-clean" in case["events"]:
            assert (
                frozen_style(dict(status="done", jobStyle=style), json.loads(settings.read_text())) == other == "clean"
            )
        configure_job(model, dict(transcriptStyle=other), prefixes)
        assert not prefixes and recognition_cache.samples_key(COHERE["model"], pcm, other) not in entries
        transcribe_raw(model, pcm)
        assert api.run_calls[-1][-1] != api.run_calls[-2][-1]
        assert frozen_style(dict(status="running", model=cohere_model.MODEL_TAG), "clean") == "verbatim"
    finally:
        model.close()


def test_cache_requires_style_exactly_for_cohere():
    for model, style in ((COHERE["model"], None), (COHERE["model"], "unknown"), ("whistle", "clean")):
        with pytest.raises(ValueError, match="style"):
            recognition_cache.segment_key(model, "0" * 64, 1, style)
