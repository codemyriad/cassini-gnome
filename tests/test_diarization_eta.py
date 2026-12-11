# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1270: the Speakers & matching ETA falls with diarizer progress and clears once it is done.

Deterministic and offline (D88): the worker's clock is injected, never read.
"""

import sys
import types
import wave

import pytest

from cassini_talk import worker_diarization as worker

# 48:03, the recording in the D-1270 report.
REPORT_MS = 48 * 60_000 + 3_000


def test_eta_minutes_rounds_up_and_is_zero_when_nothing_is_left():
    assert worker.eta_minutes(0) == 0
    assert worker.eta_minutes(-5) == 0
    assert worker.eta_minutes(float("nan")) == 0
    assert worker.eta_minutes(1) == 1
    assert worker.eta_minutes(60) == 1
    assert worker.eta_minutes(61) == 2


def test_group_remaining_starts_at_the_w7_estimate_and_falls_with_progress():
    # Before any progress report: duration × factor (W7 default 0.05) → the report's "3 min".
    start = worker.group_remaining_seconds(REPORT_MS, 0.05)
    assert worker.eta_minutes(start) == 3
    # No measured time yet: the estimate shrinks with the reported fraction.
    assert worker.group_remaining_seconds(REPORT_MS, 0.05, done=1, total=2) == pytest.approx(start / 2)
    # Once this run has a pace, that pace decides: 30 s for the first half → 30 s left.
    assert worker.group_remaining_seconds(REPORT_MS, 0.05, done=1, total=2, elapsed=30.0) == pytest.approx(30.0)
    assert worker.eta_minutes(worker.group_remaining_seconds(REPORT_MS, 0.05, 9, 10, 90.0)) == 1
    # All chunks done: nothing is left, whatever the factor said.
    assert worker.group_remaining_seconds(REPORT_MS, 0.05, done=10, total=10, elapsed=200.0) == 0
    # Malformed progress falls back to the estimate.
    assert worker.group_remaining_seconds(REPORT_MS, 0.05, done=3, total=0) == start


def _audio(path, frames):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", ""))
        stream.writeframes((100).to_bytes(2, "little", signed=True) * frames)
    return dict(id="room", path=str(path), frames=frames, sampleRate=16000, speaker="others", kind="system", offsetMs=0)


def test_worker_heartbeat_eta_falls_during_inference_and_diarized_clears_it(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    now = [1000.0]
    monkeypatch.setattr(worker, "time", types.SimpleNamespace(monotonic=lambda: now[0]))

    class Native:
        def __init__(self, *_args):
            pass

        def infer(self, _samples, notify):
            # Each quarter of the work takes 60 s on the injected clock.
            for done in (1, 2, 3, 4):
                now[0] += 60
                notify(done, 4)
            return dict(turns=[dict(speaker=0, startMs=0, endMs=900)], inferenceSeconds=240.0)

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "cassini_talk.nemotron", types.SimpleNamespace(Nemotron=Native))
    track = _audio(tmp_path / "track.wav", 16000)
    # 1 s of audio × 300 → a 5 min starting estimate.
    options = dict(scratch=tmp_path, modelPath="model", runtimePath="runtime", realtimeFactor=300)
    events = []
    summary = worker.complete(
        dict(language="en", diagnostics=[]), [track], options, lambda kind, **v: events.append(dict(type=kind, **v))
    )
    assert not summary["diarization"]["diagnostics"]
    recognised = next(e for e in events if e["type"] == "recognised")
    assert recognised["etaMinutes"] == 5  # the whole W7 estimate, not a fixed 1
    during = [e["etaMinutes"] for e in events if e["type"] == "diarizing"]
    # Measured pace: 60 s per quarter → 3, 2, 1 min left, then nothing.
    assert during == [3, 2, 1, 0]
    assert during == sorted(during, reverse=True)
    diarized = [e for e in events if e["type"] == "diarized"]
    assert diarized and all(e["etaMinutes"] == 0 for e in diarized)


def test_diarized_eta_counts_only_the_groups_still_to_run(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    now = [0.0]
    monkeypatch.setattr(worker, "time", types.SimpleNamespace(monotonic=lambda: now[0]))

    class Native:
        def __init__(self, *_args):
            pass

        def infer(self, samples, _notify):
            return dict(turns=[], inferenceSeconds=0.0)

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "cassini_talk.nemotron", types.SimpleNamespace(Nemotron=Native))
    first = _audio(tmp_path / "a.wav", 16000)
    second = dict(_audio(tmp_path / "b.wav", 16000), id="guest", speaker="track-guest", kind="remote")
    first.update(speaker="track-host", kind="remote")
    options = dict(scratch=tmp_path, modelPath="model", runtimePath="runtime", realtimeFactor=120)
    events = []
    worker.run([first, second], options, lambda kind, **v: events.append(dict(type=kind, **v)))
    diarized = [(e["groupId"], e["etaMinutes"]) for e in events if e["type"] == "diarized" and e["first"]]
    # After the first group, the second's 2 min remain; after the last, nothing.
    assert [eta for _group, eta in diarized] == [2, 0]


def test_group_checked_ms_follows_the_diarizer_and_ignores_malformed_progress():
    """D121 (D-1411): the running group's checked audio, from the diarizer's done/total."""
    assert worker.group_checked_ms(60_000, 0, 4) == 0
    assert worker.group_checked_ms(60_000, 1, 4) == 15_000
    assert worker.group_checked_ms(60_000, 4, 4) == 60_000
    assert worker.group_checked_ms(60_000, 9, 4) == 60_000
    assert worker.group_checked_ms(60_000, 3, 0) == 0
    assert worker.group_checked_ms(60_000, 1.5, 4) == 0


def test_speaker_stage_progress_counts_checked_audio_over_every_eligible_group(tmp_path, monkeypatch):
    """D121 (D-1411): Speakers & matching reports checked / total group audio, never frozen."""
    pytest.importorskip("numpy")
    now = [0.0]
    monkeypatch.setattr(worker, "time", types.SimpleNamespace(monotonic=lambda: now[0]))

    class Native:
        def __init__(self, *_args):
            pass

        def infer(self, _samples, notify):
            for done in (1, 2, 3, 4):
                now[0] += 2  # past the 1 s heartbeat pace on the injected clock
                notify(done, 4)
            return dict(turns=[], inferenceSeconds=0.0)

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "cassini_talk.nemotron", types.SimpleNamespace(Nemotron=Native))
    first = dict(_audio(tmp_path / "a.wav", 16000), speaker="track-host", kind="remote")
    second = dict(_audio(tmp_path / "b.wav", 32000), id="guest", speaker="track-guest", kind="remote")
    options = dict(scratch=tmp_path, modelPath="model", runtimePath="runtime", realtimeFactor=1)
    events = []
    worker.run([first, second], options, lambda kind, **v: events.append(dict(type=kind, **v)))
    progress = [e for e in events if e["type"] in ("diarizing", "diarized")]
    assert progress and all(e["speakersTotalMs"] == 3_000 for e in progress)
    done = [e["speakersDoneMs"] for e in progress]
    assert done == sorted(done), "Speakers checked never goes back"
    heartbeats = [e["speakersDoneMs"] for e in events if e["type"] == "diarizing"]
    # Quarter steps through the 1 s group, then through the 2 s group after it.
    assert {250, 500, 750, 1_000, 1_500, 2_000, 2_500, 3_000} <= set(heartbeats)
    diarized = [e["speakersDoneMs"] for e in events if e["type"] == "diarized"]
    assert diarized == [1_000, 3_000]
