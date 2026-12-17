# SPDX-License-Identifier: GPL-3.0-or-later
"""D118 (D-1368): live speaker names while recording (HARMONY §3.1).

Tier 1 track labels, Tier 2 window stitching, live CAM++ naming, the shedding
ladder and the Stop-time batch-equivalence gate. Deterministic and offline: no
model, no clock, no sleeps (D88).
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from zirmeto import live_resources, live_speakers, voices_logic
from zirmeto.live_resources import LiveTranscriptionGate
from zirmeto.live_speakers import (
    LiveSpeakers,
    WindowStitcher,
    batch_equivalent,
    participant_name,
    print_pieces,
    speaker_label,
    track_label,
    turns_sha256,
    window_state,
)
from zirmeto.live_transcript import LiveSegment, LiveTranscripts

GIB = 1024**3


# --- Tier 1: zero-ML track labels ----------------------------------------------------------


def test_tier1_labels_come_from_the_track_with_the_shared_catalog():
    assert track_label("mic", "microphone").text == "You"
    assert track_label("loc", "local").key == "me"
    assert track_label("sys", "system").text == "Others"
    # A Browser Companion participant track carries the name the call showed.
    named = track_label("t1", "remote", "Alex Doe")
    assert (named.key, named.text, named.provisional) == ("track-t1", "Alex Doe", False)
    # An unnamed remote track is unseparated remote audio.
    assert track_label("t2", "tab").text == "Others"
    # The microphone is You even if a label claims otherwise.
    assert track_label("mic", "microphone", "Mallory").text == "You"


def test_participant_name_only_trusts_dom_labels_of_remote_tracks():
    assert participant_name(dict(kind="remote", label="  Alex​  Doe ", labelSource="dom")) == "Alex Doe"
    assert participant_name(dict(kind="remote", label="track-1", labelSource="browser")) is None
    assert participant_name(dict(kind="system", label="Speakers", labelSource="dom")) is None
    assert participant_name(dict(kind="microphone", label="Me", labelSource="dom")) is None
    assert participant_name(dict(kind="remote", label="​", labelSource="dom")) is None
    assert participant_name(dict(kind="remote", label="x" * 5000, labelSource="dom")) == "x" * 200
    assert participant_name("nope") is None


def test_tier1_lines_use_their_track_until_tier2_places_them():
    you = LiveSegment(0, "mic", "k1", "microphone", "Hello.")
    them = LiveSegment(5000, "sys", "k2", "system", "Hi there.", duration_ms=2000)
    alex = LiveSegment(9000, "t1", "k3", "remote", "Morning.", name="Alex")
    assert [speaker_label(s).text for s in (you, them, alex)] == ["You", "Others", "Alex"]

    speakers = LiveSpeakers()
    speakers.add_turns("sys", [[4000, 8000, 1]])
    snapshot = speakers.snapshot()
    placed = speaker_label(them, snapshot)
    assert (placed.key, placed.text, placed.provisional) == ("sys~1", "Speaker 2", True)
    # Lines on other tracks, or outside every live turn, keep Tier 1.
    assert speaker_label(you, snapshot).text == "You"
    assert speaker_label(LiveSegment(20000, "sys", "k4", "system", "Later."), snapshot).text == "Others"

    speakers.set_voice_names({("sys", 1): ("Sam", "voice_1")})
    named = speaker_label(them, speakers.snapshot())
    assert (named.key, named.text, named.provisional) == ("sys~1", "Sam", False)


# --- Tier 2: stitching windows into stable live speakers -----------------------------------


def turn(start, end, speaker):
    return dict(startMs=start, endMs=end, speaker=speaker)


def test_stitcher_keeps_speaker_numbers_across_overlapping_windows():
    stitcher = WindowStitcher()
    first = stitcher.stitch([turn(0, 14000, 0), turn(14000, 21000, 1), turn(21000, 28000, 0)], 0, 28000)
    assert first == [(0, 14000, 0), (14000, 21000, 1), (21000, 28000, 0)]
    # The next window numbers the same voices the other way round, and a third voice appears.
    second = stitcher.stitch(
        [turn(14000, 21000, 0), turn(21000, 28000, 1), turn(28000, 34000, 0), turn(34000, 42000, 2)], 14000, 42000
    )
    # Only what follows the committed part is new; window speaker 0 is live 1, 1 is live 0.
    assert second == [(28000, 34000, 1), (34000, 42000, 2)]
    assert stitcher.mapping == {0: 1, 1: 0, 2: 2}
    assert stitcher.speakers == 3


def test_stitcher_needs_real_overlap_and_never_gives_one_live_id_twice():
    stitcher = WindowStitcher()
    stitcher.stitch([turn(0, 28000, 0)], 0, 28000)
    # Both window speakers overlap live 0; the larger overlap wins, the other is new.
    fresh = stitcher.stitch([turn(14000, 27000, 0), turn(27000, 28000, 1), turn(28000, 30000, 1)], 14000, 42000)
    assert stitcher.mapping == {0: 0, 1: 1}
    assert fresh == [(28000, 30000, 1)]
    # A window speaker touching a live one for less than MIN_LINK_MS is someone new.
    stitcher = WindowStitcher()
    stitcher.stitch([turn(0, 28000, 0)], 0, 28000)
    stitcher.stitch([turn(27800, 40000, 0)], 14000, 42000)
    assert stitcher.mapping == {0: 1}


def test_stitcher_ignores_malformed_turns_and_clips_to_the_window():
    stitcher = WindowStitcher()
    fresh = stitcher.stitch(
        [turn(-500, 1000, 0), dict(startMs="x"), turn(2000, 1000, 1), turn(0, 1000, 99), turn(27000, 40000, 1)],
        0,
        28000,
    )
    assert fresh == [(0, 1000, 0), (27000, 28000, 1)]


def test_stitcher_memory_stays_bounded_on_long_meetings():
    stitcher = WindowStitcher()
    for window in range(2000):  # 2000 hops of 14 s, about 7.8 hours
        start = window * 14000
        # Two voices take 7 s turns; Sortformer numbers each window afresh (first heard is 0).
        voices = [(start + k * 7000) // 7000 % 2 for k in range(4)]
        local = {voice: index for index, voice in enumerate(dict.fromkeys(voices))}
        stitcher.stitch(
            [turn(start + k * 7000, start + (k + 1) * 7000, local[voices[k]]) for k in range(4)],
            start,
            start + 28000,
        )
    assert stitcher.speakers == 2
    assert len(stitcher.turns) <= 6


def test_print_pieces_trim_edges_and_skip_overlapped_speech():
    turns = [(0, 3000, 0), (2500, 4000, 1), (5000, 9000, 0)]
    assert print_pieces(turns, 0) == [(200, 2500), (5200, 8800)]
    assert print_pieces(turns, 0, limit_ms=3000) == [(200, 2500), (5200, 5900)]
    assert print_pieces(turns, 7) == []


# --- App-side store and snapshot ------------------------------------------------------------


def test_live_speakers_store_names_in_place_from_the_whole_joint_match():
    speakers = LiveSpeakers()
    assert speakers.add_turns("sys", [[0, 1000, 0], [1000, 2000, 1], "bad", [5, 1, 0], [0, 1, -1], [0.5, 2, 0]])
    assert speakers.revision == 1
    assert not speakers.add_turns("sys", [])
    snapshot = speakers.snapshot()
    assert snapshot.speaker_at("sys", 100, 900) == 0
    assert snapshot.speaker_at("sys", 800, 1900) == 1  # more speech of live 1
    assert snapshot.speaker_at("other", 0, 10) is None
    assert speakers.set_voice_names({("sys", 0): ("Alex", "voice_a")})
    revision = speakers.revision
    assert not speakers.set_voice_names({("sys", 0): ("Alex", "voice_a")})  # no change, no new revision
    assert speakers.revision == revision
    # A later joint match gives the voice to live 1: live 0 loses it, the voice names one speaker.
    assert speakers.set_voice_names({("sys", 1): ("Alex", "voice_a")})
    assert speakers.names == {("sys", 1): "Alex"} and speakers.voices == {("sys", 1): "voice_a"}
    assert speakers.set_voice_names({("sys", 0): ("Alex", "voice_a"), ("sys", 1): ("Alex", "voice_a")})
    assert speakers.names == {("sys", 0): "Alex"}
    assert speakers.set_voice_names({})  # nobody matches any more: no stale names
    assert speakers.names == {}
    # Old snapshots never change under a reader.
    assert snapshot.names == {}


def test_live_speakers_keep_a_bounded_set_of_prints_for_joint_matching(monkeypatch):
    monkeypatch.setattr(live_speakers, "MAX_PRINTS", 2)
    speakers = LiveSpeakers()
    assert speakers.add_print("sys", 0, [1.0, 0.0]) == {("sys", 0): (1.0, 0.0)}
    assert set(speakers.add_print("sys", 1, [0.0, 1.0])) == {("sys", 0), ("sys", 1)}
    assert speakers.add_print("sys", 2, [1.0, 1.0]) is None  # full: a new speaker is not kept
    assert speakers.add_print("sys", 0, [0.5, 0.5])[("sys", 0)] == (0.5, 0.5)  # a known one updates


def test_live_speakers_store_is_bounded_and_lookups_stay_local(monkeypatch):
    monkeypatch.setattr(live_speakers, "MAX_TURNS", 1000)
    speakers = LiveSpeakers()
    for index in range(5000):
        speakers.add_turns("sys", [[index * 1000, index * 1000 + 900, index % 3]])
    snapshot = speakers.snapshot()
    starts, rows = snapshot.turns["sys"]
    assert len(rows) <= 1000 + 1000 // 8
    assert snapshot.speaker_at("sys", 4999 * 1000, 4999 * 1000 + 500) == 4999 % 3


def test_live_transcripts_hand_out_speaker_snapshots_only_when_they_change(tmp_path):
    live = LiveTranscripts()
    folder = tmp_path / "m"
    assert live.speakers(folder) is None
    live.add([folder], LiveSegment(0, "sys", "k", "system", "Hi."))
    serial, first = live.speakers(folder)
    assert first.revision == 0
    assert live.speakers(folder, (serial, 0)) is None
    assert live.add_speaker_turns([folder], "sys", [[0, 1000, 0]])
    serial, second = live.speakers(folder, (serial, 0))
    assert second.revision == 1
    assert live.name_speakers([folder], {("sys", 0): ("Alex", "voice_a")})
    assert live.speakers(folder, (serial, 1))[1].names == {("sys", 0): "Alex"}
    assert not live.add_speaker_turns([], "sys", [[0, 1, 0]])
    assert not live.add_speaker_turns([folder], 3, [[0, 1, 0]])


# --- Shedding ladder (HARMONY §3.1) ---------------------------------------------------------


def ladder(gate):
    return (gate.allowed, gate.speakers, gate.voiceprints, gate.level)


def test_ladder_starts_bottom_up_and_sheds_top_down():
    gate = LiveTranscriptionGate(probe=lambda _pid: None, cpus=12)
    roomy = (8.0, 8 * GIB)
    gate.observe(*roomy)
    # Recognition first; the rungs above need RESUME_AFTER samples once it runs.
    assert ladder(gate) == (True, False, False, live_resources.LEVEL_NO_SPEAKERS)
    gate.observe(*roomy)
    assert ladder(gate) == (True, True, False, live_resources.LEVEL_NO_VOICEPRINTS)
    gate.observe(*roomy)
    assert ladder(gate) == (True, True, True, live_resources.LEVEL_FULL)
    # Busy enough to shed voice prints only (two busy samples, like recognition).
    for _ in range(live_resources.PAUSE_AFTER):
        gate.observe(3.5, 8 * GIB)
    assert ladder(gate) == (True, True, False, live_resources.LEVEL_NO_VOICEPRINTS)
    for _ in range(live_resources.PAUSE_AFTER):
        gate.observe(2.5, 8 * GIB)
    assert ladder(gate) == (True, False, False, live_resources.LEVEL_NO_SPEAKERS)
    for _ in range(live_resources.PAUSE_AFTER):
        gate.observe(1.0, 8 * GIB)
    assert ladder(gate) == (False, False, False, live_resources.LEVEL_NO_RECOGNITION)
    # Room again: recognition resumes first, then speakers and prints after their own hysteresis.
    levels = []
    for _ in range(6):
        gate.observe(*roomy)
        levels.append(gate.level)
    assert levels == sorted(levels, reverse=True)
    assert levels[-1] == live_resources.LEVEL_FULL
    assert levels[0] != live_resources.LEVEL_FULL


def test_ladder_sheds_everything_at_once_when_memory_runs_short_and_respects_rung_memory():
    gate = LiveTranscriptionGate(probe=lambda _pid: None, cpus=12)
    for _ in range(4):
        gate.observe(8.0, 8 * GIB)
    assert gate.level == live_resources.LEVEL_FULL
    # Memory between the print and speaker floors: prints go at once, speakers stay.
    gate.observe(8.0, 1.5 * GIB)
    assert ladder(gate) == (True, True, False, live_resources.LEVEL_NO_VOICEPRINTS)
    gate.observe(8.0, 512 * 1024 * 1024)
    assert ladder(gate) == (False, False, False, live_resources.LEVEL_NO_RECOGNITION)


def test_ladder_never_runs_live_speakers_on_machines_without_room_for_them():
    gate = LiveTranscriptionGate(probe=lambda _pid: None, cpus=live_resources.DIARIZE_MIN_CPUS - 1)
    for _ in range(5):
        gate.observe(4.9, 8 * GIB)
    assert ladder(gate) == (True, False, False, live_resources.LEVEL_NO_SPEAKERS)
    gate.reset()
    assert gate.level == live_resources.LEVEL_NO_RECOGNITION


def test_ladder_thresholds_rise_with_each_rung():
    r = live_resources
    assert r.PAUSE_FREE_CPUS < r.PAUSE_DIARIZE_FREE_CPUS < r.PAUSE_VOICEPRINT_FREE_CPUS
    assert r.RESUME_FREE_CPUS < r.RESUME_DIARIZE_FREE_CPUS < r.RESUME_VOICEPRINT_FREE_CPUS
    assert r.PAUSE_MEMORY < r.PAUSE_DIARIZE_MEMORY < r.PAUSE_VOICEPRINT_MEMORY
    assert r.RESUME_MEMORY < r.RESUME_DIARIZE_MEMORY < r.RESUME_VOICEPRINT_MEMORY


# --- Stop-time gate ---------------------------------------------------------------------------


def test_windowed_live_diarization_is_never_batch_equivalent():
    params = dict(minDurationOn=0.3, minDurationOff=0.5)
    windowed = window_state(model="m", params=params, turns_digest="d", turn_count=1)
    assert windowed["windowed"] is True and windowed["turnCount"] == 1
    assert not batch_equivalent(windowed, model="m", params=params, input_sha256="h", duration_ms=1000)
    # Even a windowed state claiming every other field matches is refused.
    assert not batch_equivalent(
        dict(
            windowed, turns=[[0, 1000, 0]], turnsSHA256=turns_sha256([[0, 1000, 0]]), inputSHA256="h", durationMs=1000
        ),
        model="m",
        params=params,
        input_sha256="h",
        duration_ms=1000,
    )
    whole = dict(
        windowed,
        windowed=False,
        turns=[[0, 1000, 0]],
        turnsSHA256=turns_sha256([[0, 1000, 0]]),
        inputSHA256="h",
        durationMs=1000,
    )
    assert batch_equivalent(whole, model="m", params=params, input_sha256="h", duration_ms=1000)
    for change in (
        dict(model="other"),
        dict(params=dict(minDurationOn=0.1)),
        dict(inputSHA256="x"),
        dict(durationMs=999),
        dict(turnsSHA256="0" * 64),
        dict(format="other"),
    ):
        assert not batch_equivalent(dict(whole, **change), model="m", params=params, input_sha256="h", duration_ms=1000)
    assert not batch_equivalent(None, model="m", params=params, input_sha256="h", duration_ms=1000)
    assert not batch_equivalent(
        {k: v for k, v in whole.items() if k != "windowed"},
        model="m",
        params=params,
        input_sha256="h",
        duration_ms=1000,
    )


# --- The child engine (fake model and extractor) -------------------------------------------


class FakeModel:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def infer(self, samples):
        self.calls.append(len(samples))
        return dict(turns=self.script.pop(0) if self.script else [])


class FakeDiarizer:
    def __init__(self, model, *, loads=True):
        self.model = None
        self._model = model
        self.loads = loads
        self.warmed = 0

    def revalidate(self, _options):
        return self.model is self._model and self.loads

    def warm(self, _options):
        self.warmed += 1
        if self.loads:
            self.model = self._model
        return self.loads


class FakeExtractor:
    """Enforces the real SpeakerExtractor.embed limits (campplus.py): chunk size and speech budget."""

    def __init__(self):
        self.calls = []
        self.chunks = []
        self.closed = False

    def embed(self, chunks):
        if any(not 0 < len(c) <= 160000 for c in chunks):
            raise ValueError("Invalid speaker window")
        total = sum(len(c) for c in chunks)
        if total > voices_logic.MAX_SECONDS * 16000:
            raise ValueError("Speaker print exceeds its speech budget")
        self.chunks.append([len(c) for c in chunks])
        self.calls.append(total)
        return dict(embedding=[1.0] + [0.0] * 511, seconds=total / 16000)

    def close(self):
        self.closed = True


def feed(window, seconds, start=None):
    np = pytest.importorskip("numpy")
    first = window.end if start is None else start
    for offset in range(0, seconds * 16000, 8192):
        count = min(8192, seconds * 16000 - offset)
        window.feed(first + offset, np.full(count, 0.1, dtype="<f4"))


def engine_for(script, *, voices=True, extractor=None, loads=True):
    from zirmeto.live_diarizer import LiveSpeakerEngine

    events = []
    model = FakeModel(script)
    diarizer = FakeDiarizer(model, loads=loads)
    extractor = extractor or FakeExtractor()
    engine = LiveSpeakerEngine(
        lambda kind, **payload: events.append((kind, payload)),
        "/rec",
        diarizer=diarizer,
        diarization_options=dict(modelPath="m", runtimePath="r"),
        voices=dict(modelPath="v", runtimePath="r") if voices else None,
        extractor_factory=lambda _voices: extractor,
    )
    return engine, events, model, diarizer, extractor


def test_live_window_keeps_only_the_newest_window_and_is_due_every_hop():
    pytest.importorskip("numpy")
    from zirmeto.live_diarizer import LiveWindow

    window = LiveWindow("sys", lambda sample: 1000 + sample * 1000 // 16000)
    feed(window, 3)
    assert not window.due()  # shorter than MIN_WINDOW_SAMPLES
    feed(window, 12)
    assert window.due()
    window.ran_to = window.end
    feed(window, 20)
    first, samples = window.samples()
    assert len(samples) == live_speakers.WINDOW_SAMPLES
    assert first == window.end - live_speakers.WINDOW_SAMPLES
    assert window._length < live_speakers.WINDOW_SAMPLES + 8192 + 1
    # A jump (the follower restarted the track) starts a new window.
    feed(window, 5, start=window.end + 160000)
    assert window.start == window.end - 5 * 16000


def drain_engine(engine, window):
    # At most two loads, one inference and one embedding per model speaker.
    for count in range(4 + live_speakers.MAX_SPEAKERS):
        if not engine.step(window):
            return count
    pytest.fail("live speaker work did not settle")


def test_engine_emits_stable_live_turns_and_one_print_per_speaker():
    pytest.importorskip("numpy")
    from zirmeto.live_diarizer import LiveWindow

    engine, events, model, diarizer, extractor = engine_for(
        [
            [turn(0, 10000, 0), turn(10000, 20000, 1), turn(20000, 28000, 0)],
            [turn(0, 6000, 1), turn(6000, 14000, 0), turn(14000, 28000, 0)],
        ]
    )
    window = LiveWindow("sys", lambda sample: 60000 + sample * 1000 // 16000)
    assert not engine.step(window)  # nothing buffered yet
    feed(window, 28)
    assert drain_engine(engine, window)
    assert diarizer.warmed == 1 and model.calls == [28 * 16000]
    assert not engine.step(window)  # not due again until a hop of new audio
    feed(window, 14)
    assert drain_engine(engine, window)
    speakers = [p for k, p in events if k == "follow-speakers"]
    assert speakers[0]["turns"] == [[60000, 70000, 0], [70000, 80000, 1], [80000, 88000, 0]]
    # Window 2 starts at 74 s and numbers the voices the other way round: its speaker 0 is live 0.
    assert speakers[1]["turns"] == [[88000, 102000, 0]]
    prints = [p for k, p in events if k == "follow-voiceprint"]
    assert sorted(p["speaker"] for p in prints) == [0, 1]
    assert all(len(p["embedding"]) == voices_logic.DIMENSION and p["track"] == "sys" for p in prints)
    assert len(extractor.calls) == 2  # never printed twice
    report = engine.report()
    assert report["runs"] == 2 and report["state"]["windowed"] is True
    assert report["state"]["turnCount"] == 4 and len(report["state"]["turnsSHA256"]) == 64


def test_engine_prints_a_long_unbroken_turn_in_chunks_the_extractor_accepts():
    # Review of #515: one 14 s turn used to be one 13.6 s chunk, which CAM++ rejects, and
    # the failure switched live voice naming off for the rest of the recording.
    pytest.importorskip("numpy")
    from zirmeto.live_diarizer import MAX_CHUNK_SAMPLES, LiveWindow

    assert MAX_CHUNK_SAMPLES == 160000
    engine, events, _model, _diarizer, extractor = engine_for([[turn(0, 14000, 0), turn(14000, 28000, 1)]])
    window = LiveWindow("sys", lambda sample: sample * 1000 // 16000)
    feed(window, 28)
    assert drain_engine(engine, window)
    prints = [p for k, p in events if k == "follow-voiceprint"]
    assert sorted(p["speaker"] for p in prints) == [0, 1]
    assert not engine._extractor_failed and not extractor.closed
    # Each 13.6 s clean turn goes in whole, as consecutive chunks of at most 10 s.
    assert extractor.chunks == [[160000, 57600], [160000, 57600]]


def test_engine_sheds_prints_then_speakers_and_frees_the_print_model():
    pytest.importorskip("numpy")
    from zirmeto.live_diarizer import LiveWindow

    engine, events, model, _diarizer, extractor = engine_for([[turn(0, 28000, 0)]] * 3)
    window = LiveWindow("sys", lambda sample: sample * 1000 // 16000)
    feed(window, 28)
    engine.set_allowed(True, False)
    assert drain_engine(engine, window)
    assert [k for k, _ in events] == ["follow-speakers"]  # no print while prints are shed
    engine.set_allowed(True, True)
    feed(window, 14)
    assert drain_engine(engine, window)
    assert [k for k, _ in events][-1] == "follow-voiceprint"
    engine.set_allowed(False, True)  # shedding speakers sheds prints too
    assert extractor.closed and not engine.voiceprints
    feed(window, 14)
    assert not engine.step(window)
    assert len(model.calls) == 2


def test_engine_gives_up_quietly_when_a_model_is_missing_or_fails():
    pytest.importorskip("numpy")
    from zirmeto.live_diarizer import LiveWindow

    engine, events, _model, _diarizer, _extractor = engine_for([], loads=False)
    window = LiveWindow("sys", lambda sample: sample * 1000 // 16000)
    feed(window, 28)
    assert drain_engine(engine, window) == 1 and engine.unavailable and events == []

    class Broken:
        def infer(self, _samples):
            raise RuntimeError("boom")

    engine, events, _model, diarizer, _extractor = engine_for([])
    diarizer._model = Broken()
    assert drain_engine(engine, window) == 2 and engine.unavailable and events == []

    class BadExtractor(FakeExtractor):
        def embed(self, chunks):
            raise RuntimeError("boom")

    bad = BadExtractor()
    engine, events, _model, _diarizer, _extractor = engine_for([[turn(0, 28000, 0)]], extractor=bad)
    window = LiveWindow("sys", lambda sample: sample * 1000 // 16000)
    feed(window, 28)
    assert drain_engine(engine, window)
    assert [k for k, _ in events] == ["follow-speakers"] and bad.closed


# --- The follow loop: live speakers only when recognition has caught up -------------------


class ScriptedReader:
    def __init__(self, box, script):
        self.box = box
        self.script = list(script)

    def try_readline(self, _timeout=0.0, **_kw):
        if not self.script:
            raise AssertionError("follow loop kept reading after the script ended")
        command = self.script.pop(0)
        if callable(command):
            command = command(self.box)
        return None if command is None else (json.dumps(command) + "\n").encode()


@pytest.mark.parametrize("interrupt", ["speech", "pressure", "stop", "replace"])
def test_follow_loop_yields_between_live_calls(monkeypatch, interrupt):
    from zirmeto import live_diarizer, session_follower

    order = []
    window = live_diarizer.LiveWindow("sys", lambda sample: sample // 16)
    feed(window, 28)
    model = FakeModel([[turn(0, 14000, 0), turn(14000, 28000, 1)]])
    warm = FakeDiarizer(model)
    warm.model = model
    stop = {"type": "follow-stop"}

    class Follower:
        tracks = {}
        segments_decoded = 0
        ready = False
        current = window

        def refresh(self):
            if order == ["infer", "embed", "speech"]:
                self.ready = True
            if order == ["infer", "embed", "replace"]:
                self.current = live_diarizer.LiveWindow("sys", lambda sample: sample // 16)

        def step(self):
            if not self.ready:
                return False
            self.ready = False
            self.segments_decoded += 1
            order.append("decode")
            return True

        def live_window(self):
            return self.current

        def all_drained(self):
            return False

        def ready_for_diarizer_warm(self):
            return False

        def export_prefixes(self):
            return {}

        def close_diarization_staging(self):
            pass

    class Extractor(FakeExtractor):
        def embed(self, chunks):
            order.append("embed")
            return super().embed(chunks)

    follower = Follower()
    extractor = Extractor()
    monkeypatch.setattr(session_follower, "SessionFollower", lambda *args, **kwargs: follower)
    monkeypatch.setattr(live_diarizer, "_speaker_extractor", lambda voices: extractor)
    prints = []

    def emit(kind, **payload):
        if kind == "follow-speakers":
            order.append("infer")
        elif kind == "follow-voiceprint":
            prints.append(payload["speaker"])
        elif kind == "follow-stopped":
            order.append("stopped")

    def inject(_box):
        assert order == ["infer", "embed"]
        order.append(interrupt)
        if interrupt == "pressure":
            return {"type": "follow-live", "diarize": True, "voiceprints": False}
        if interrupt == "stop":
            return stop
        return None

    # One poll each before inference, extractor load and the first embedding.
    script = [None, None, None, inject, None, stop]
    if interrupt == "pressure":
        # Both levels are queued. The older permission must not start another embedding.
        script.insert(3, {"type": "follow-live", "diarize": True, "voiceprints": True})
    session_follower.run_follow_loop(
        object(),
        Path("/nonexistent"),
        dict(directory="/rec", model="whistle@" + "a" * 64, diarization={}, liveSpeakers=dict(voices={})),
        emit,
        reader=ScriptedReader({}, script),
        detector=object(),
        prefix_store={},
        warm_diarizer=warm,
    )
    resumed = interrupt == "speech"
    assert order == ["infer", "embed", interrupt, *(["decode", "embed"] if resumed else []), "stopped"]
    assert follower.segments_decoded == int(resumed)
    assert prints == ([0, 1] if resumed else [0])
    assert extractor.closed


def test_restart_or_shedding_cancels_pending_prints_without_marking_success():
    from zirmeto.live_diarizer import LiveWindow

    engine, _, _, _, extractor = engine_for([[turn(0, 28000, 0)]] * 3)
    window = LiveWindow("sys", lambda sample: sample // 16)
    feed(window, 28)
    assert engine.step(window) and engine.step(window)
    engine.set_allowed(True, False)
    engine.set_allowed(True, True)
    assert not engine.step(window)
    feed(window, 14)
    assert engine.step(window)
    feed(window, 4, start=0)
    assert not engine.step(window)
    assert not engine.printed and not extractor.calls and not engine._pending
    feed(window, 24)
    assert drain_engine(engine, window) == 3
    assert len(extractor.calls) == 1


@pytest.mark.parametrize("restart", ["replacement", "gap", "rewind"])
def test_new_window_generation_does_not_inherit_committed_turns_or_prints(restart):
    from zirmeto.live_diarizer import LiveWindow

    engine, events, model, diarizer, extractor = engine_for([[turn(0, 28000, 0)]] * 2)
    window = LiveWindow("sys", lambda sample: sample // 16)
    feed(window, 28)
    drain_engine(engine, window)
    if restart == "rewind":
        feed(window, 28, start=0)
    else:
        if restart == "gap":
            assert not engine.step(None)
        window = LiveWindow("tab", lambda sample: sample // 16)
        feed(window, 28)
    drain_engine(engine, window)

    assert [p["track"] for kind, p in events if kind == "follow-speakers"] == ["sys", window.track_id]
    assert [p["turns"] for kind, p in events if kind == "follow-speakers"] == [[[0, 28000, 0]], [[0, 28000, 1]]]
    assert [(p["track"], p["speaker"]) for kind, p in events if kind == "follow-voiceprint"] == [
        ("sys", 0),
        (window.track_id, 1),
    ]
    assert diarizer.warmed == 1 and len(model.calls) == len(extractor.calls) == 2
    assert engine.turn_count == 2

    # Replay the worker events through the live store and the actual saved-voice matcher.
    from zirmeto.live_transcript import LiveTranscripts
    from zirmeto.transcription import matched_live_names

    live = LiveTranscripts()
    folder = Path("/rec")
    voices = [dict(id="voice_a", name="Alex", model=voices_logic.REVISION, mean=[1.0] + [0.0] * 511)]
    for kind, event in events:
        track, generation = event["track"], event["generation"]
        if kind == "follow-speakers":
            live.add_speaker_turns([folder], track, event["turns"], generation=generation, start=event["fromMs"])
        elif kind == "follow-voiceprint":
            prints = live.add_voice_print([folder], track, event["speaker"], event["embedding"], generation=generation)
            assert len(prints) == 1
            live.name_speakers([folder], matched_live_names(prints, voices), generation=generation)
    _, snapshot = live.speakers(folder)
    assert snapshot.speaker_at(window.track_id, 200, 2000) == 1
    assert snapshot.names[(window.track_id, 1)] == "Alex"
    if restart == "rewind":
        assert ("sys", 0) not in snapshot.names
    else:
        assert snapshot.names[("sys", 0)] == "Alex"


def test_rewind_clips_replaced_turns_and_ignores_stale_voiceprints():
    store = live_speakers.LiveSpeakers()
    store.add_turns("sys", [[0, 4000, 0], [4000, 5000, 1]], generation=1, start=0)
    store.set_voice_names({("sys", 0): ("Alex", "a"), ("sys", 1): ("Sam", "s")}, generation=1)
    store.add_turns("sys", [[3000, 5000, 2]], generation=2, start=2000)
    assert store.add_print("sys", 0, [1.0], generation=1) is None
    assert not store.set_voice_names({}, generation=1)
    snapshot = store.snapshot()
    assert snapshot.speaker_at("sys", 100, 1900) == 0
    assert snapshot.speaker_at("sys", 2100, 2900) is None
    assert snapshot.speaker_at("sys", 3500, 4500) == 2
    assert snapshot.names == {("sys", 0): "Alex"}


def test_engine_never_infers_with_unchecked_retained_model():
    from zirmeto.live_diarizer import LiveWindow

    engine, _, model, diarizer, _ = engine_for([[turn(0, 28000, 0)]], loads=False)
    diarizer.model = model
    window = LiveWindow("sys", lambda sample: sample // 16)
    feed(window, 28)
    drain_engine(engine, window)
    assert diarizer.warmed == 1 and not model.calls and engine.unavailable


def test_silent_rewind_still_retires_stale_labels():
    from zirmeto.live_diarizer import LiveWindow

    engine, events, *_ = engine_for([[turn(0, 28000, 0)], []], voices=False)
    window = LiveWindow("sys", lambda sample: sample // 16)
    feed(window, 28)
    drain_engine(engine, window)
    feed(window, 28, start=0)
    drain_engine(engine, window)
    assert [event["turns"] for _, event in events] == [[[0, 28000, 0]], []]
    assert events[-1][1]["fromMs"] == 0


@pytest.mark.parametrize("reason", ["memory", "scratch", "signature", "path", "valid"])
def test_revalidate_never_cold_loads_a_diarizer(monkeypatch, reason):
    from unittest.mock import Mock

    from zirmeto import scratch_budget, worker_diarization

    warm = worker_diarization.WarmDiarizer()
    instance = warm.model = Mock()
    warm.model_path, warm.runtime_path = "m", "r"
    monkeypatch.setattr(warm, "_signatures_match", lambda *_args: reason != "signature")
    monkeypatch.setattr(scratch_budget, "shortfall", lambda *_a, **_kw: reason == "scratch")
    options = dict(modelPath="m", runtimePath="other" if reason == "path" else "r")
    assert warm.revalidate(options, mem_available=lambda: 0 if reason == "memory" else 10**10) == (reason == "valid")
    if reason == "valid":
        assert warm.model is instance
        instance.close.assert_not_called()
    else:
        assert warm.model is None
        instance.close.assert_called_once_with()


def test_continuous_speaker_gets_one_print_as_full_window_rolls():
    from zirmeto.live_diarizer import LiveWindow

    engine, events, model, _, extractor = engine_for([[turn(0, 28000, 0)]] * 20)
    window = LiveWindow("sys", lambda sample: sample // 16)
    feed(window, 28)
    assert engine.step(window)  # warm
    assert engine.step(window)  # inference
    feed(window, 1)
    assert engine.step(window)  # load extractor
    feed(window, 1)
    assert engine.step(window)  # embed
    feed(window, 12)  # complete the first 14 s hop
    for _ in range(19):
        assert engine.step(window)  # next hop
        feed(window, 1)
        assert not engine.step(window)
        feed(window, 13)
    assert len(model.calls) == 20
    assert extractor.calls == [25800 * 16]  # 2 s rolled out, 200 ms trimmed at the end
    assert [p["speaker"] for k, p in events if k == "follow-voiceprint"] == [0]


@pytest.mark.parametrize(("advance", "expected_ms"), [(1, [12800, 13600]), (10, [13600])])
def test_pending_prints_are_bounded_by_one_window(advance, expected_ms):
    from zirmeto.live_diarizer import LiveWindow

    turns = [turn(0, 14000, 0), turn(14000, 28000, 1)]
    engine, events, _, _, extractor = engine_for([turns] * 100)
    window = LiveWindow("sys", lambda sample: sample // 16)
    feed(window, 28)
    assert engine.step(window)  # warm
    peak = 0
    for hop in range(100):
        if hop:
            feed(window, 14)
        assert engine.step(window)
        peak = max(peak, len(engine._pending))
        for _, ranges in engine._pending:
            assert all(window.end - window.window <= start < end <= window.end for start, end in ranges)
    assert peak == 2 and not extractor.calls and not engine.printed
    # The first speaker retains 12.8 s after one second, only 3.8 s after ten.
    feed(window, advance)
    assert drain_engine(engine, window) == 1 + len(expected_ms)
    assert extractor.calls == [ms * 16 for ms in expected_ms]
    assert len([p for k, p in events if k == "follow-voiceprint"]) == len(expected_ms)


def test_follow_loop_runs_live_speakers_after_recognition_and_obeys_follow_live(monkeypatch):
    pytest.importorskip("numpy")
    from zirmeto import live_diarizer, session_follower

    box = {}

    class FakeFollower:
        def __init__(self, *_a, live_speakers=False, **_kw):
            self.live_speakers = live_speakers
            self.tracks = {}
            self.segments_decoded = 0
            self.pending = 2  # recognition work to do before speakers may run
            self.window = object()
            box["follower"] = self

        def refresh(self):
            pass

        def step(self):
            if self.pending:
                self.pending -= 1
                return True
            return False

        def live_window(self):
            return self.window

        def all_drained(self):
            return False

        def export_prefixes(self):
            return {}

        def export_diarization_staged(self):
            return {}

        def close_diarization_staging(self):
            pass

        def ready_for_diarizer_warm(self):
            return False

    class FakeEngine:
        def __init__(self, emit, directory, **kwargs):
            self.kwargs = kwargs
            self.diarize = kwargs["diarize"]
            self.unavailable = False
            self.steps = []
            self.allowed = []
            self.closed = False
            box["engine"] = self

        def step(self, window):
            self.steps.append(box["follower"].pending)
            return False

        def set_allowed(self, diarize, voiceprints):
            self.diarize = diarize
            self.allowed.append((diarize, voiceprints))

        def report(self):
            return dict(runs=0, state=dict(windowed=True))

        def close(self):
            self.closed = True

    monkeypatch.setattr(session_follower, "SessionFollower", FakeFollower)
    monkeypatch.setattr(live_diarizer, "LiveSpeakerEngine", FakeEngine)

    script = [
        None,  # recognition step 1
        None,  # recognition step 2
        None,  # caught up: engine step
        None,  # idle wait
        {"type": "follow-live", "diarize": True, "voiceprints": False},
        None,
        None,
        {"type": "follow-stop", "drain": True},
    ]
    emitted = []
    warm = type("Warm", (), {"model": None, "close": lambda self: None, "warm": lambda self, _o: False})()
    session_follower.run_follow_loop(
        object(),
        Path("/nonexistent"),
        dict(
            directory="/tmp/x",
            model="whistle@" + "a" * 64,
            diarization=dict(modelPath="m", runtimePath="r"),
            liveSpeakers=dict(diarize=True, voiceprints=True, voices=dict(modelPath="v", runtimePath="r")),
        ),
        lambda kind, **payload: emitted.append((kind, payload)),
        reader=ScriptedReader(box, script),
        detector=object(),
        prefix_store={},
        diarization_store={},
        warm_diarizer=warm,
    )
    engine = box["engine"]
    assert box["follower"].live_speakers is True
    assert engine.steps and all(pending == 0 for pending in engine.steps)
    assert engine.allowed == [(True, False)]
    assert engine.closed
    stopped = emitted[-1]
    assert stopped[0] == "follow-stopped" and stopped[1]["liveSpeakers"]["state"]["windowed"] is True


@pytest.mark.parametrize(
    "enabled, eligible, script, expected",
    [
        (False, True, [None, "abort"], ["step", "abort"]),
        (True, True, ["shed", "abort"], ["shed", "step", "abort"]),
        (
            False,
            True,
            [None, "restore", None, None, None, "abort"],
            ["step", "restore", "step", "warm", "step", "abort"],
        ),
        (True, True, ["pause", None, None, "resume", None, "abort"], ["pause", "resume", "step", "warm", "abort"]),
        (True, False, [None, "stop"], ["step", "stop"]),
        (True, True, ["speech", None, "abort"], ["step", "follow-cache", "step", "warm", "abort"]),
        (False, True, ["speech", None, "stop"], ["step", "follow-cache", "step", "stop", "warm"]),
        (True, True, ["abort"], ["abort"]),
        (False, True, ["due", "restore", None, "stop"], ["step", "restore", "step", "warm", "stop"]),
        (
            True,
            True,
            ["shed", "due", "restore-success", None, None, None, "stop"],
            ["shed", "step", "step", "restore-success", "step", "warm", "step", "infer", "step", "stop"],
        ),
        (True, True, [None, "due", None, "stop"], ["step", "warm", "step", "stop"]),
        (False, True, ["drained", "stop"], ["step", "warm", "follow-idle", "stop"]),
        (False, True, ["late-stop"], ["late-stop", "step"]),
        (True, True, ["carried", None, "abort"], ["step", "warm", "abort"]),
        (False, True, ["retained", None, "abort"], ["checked", "step", "abort"]),
        (True, False, ["retained", None, "stop"], ["checked", "step", "stop"]),
        (False, True, ["retained", "late-stop"], ["checked", "late-stop", "step"]),
    ],
    ids=[
        "withheld",
        "shed",
        "recover-once",
        "hard-pause",
        "ineligible",
        "speech-first",
        "stop-drain",
        "stop-first",
        "due-failure",
        "due-success",
        "early-failure",
        "publication",
        "late-drain",
        "recheck-carried-model",
        "retained-while-shed",
        "retained-ineligible",
        "retained-slow-drain",
    ],
)
def test_follow_loop_diarizer_warm_priority(monkeypatch, enabled, eligible, script, expected):
    np = pytest.importorskip("numpy")
    import time
    from unittest.mock import Mock

    from zirmeto import session_follower
    from zirmeto.live_diarizer import LiveWindow

    window = LiveWindow("mic", lambda sample: sample // 16)
    window.feed(0, np.zeros(3200, dtype="<f4"))
    clock = Mock(return_value=0.0)
    monkeypatch.setattr(time, "monotonic", clock)
    events = []
    commands = {
        "shed": dict(type="follow-live", diarize=False, voiceprints=False),
        "restore": dict(type="follow-live", diarize=True, voiceprints=False),
        "pause": dict(type="follow-pause"),
        "resume": dict(type="follow-resume"),
        "abort": dict(type="follow-stop", drain=False),
        "stop": dict(type="follow-stop", drain=True),
    }

    def send(name):
        def command(_box):
            if name == "carried":
                # The worker retained a handle from a previous recording. The new
                # recording's resource and signature checks must run before inference.
                warm.model = Mock()
                warm.model.infer.side_effect = lambda samples: events.append("stale-infer") or {}
            if name in ("due", "carried"):
                window.feed(window.end, np.zeros(window.hop - window.end, dtype="<f4"))
                assert window.due()
                return None
            if name == "drained":
                follower.all_drained.return_value = True
                return None
            if name == "late-stop":
                follower.tracks["mic"] = Mock()
                events.append(name)
                return commands["stop"]
            if name == "restore-success":
                events.append(name)
                return commands["restore"]
            if name == "speech":
                follower.pending = True
                return None
            events.append(name)
            return commands[name]

        return command

    follower = Mock(spec=session_follower.SessionFollower, tracks={}, segments_decoded=0, pending=False)
    follower.live_window.return_value = window if eligible else None
    follower.all_drained.return_value = False
    follower.ready_for_diarizer_warm.return_value = eligible
    follower.export_prefixes.return_value = {"mic": object()}

    def step():
        events.append("step")
        if follower.tracks:
            clock.return_value = 1.9
            follower.tracks["mic"].has_ready_segment.return_value = False
            return True
        if follower.pending:
            follower.pending = False
            follower.segments_decoded += 1
            factory.call_args.kwargs["on_cache_entry"]({"key": "speech"})
            return True
        return False

    follower.step.side_effect = step
    factory = Mock(return_value=follower)
    monkeypatch.setattr(session_follower, "SessionFollower", factory)
    warm = Mock(model=None)

    def load(options):
        events.append("warm")
        if "restore-success" in script:
            warm.model = Mock()
            warm.model.infer.side_effect = lambda samples: events.append("infer") or {}
            return True
        return False

    warm.warm.side_effect = load
    if script[0] == "retained":
        script = script[1:]
        warm.model = Mock()

        def revalidate(options):
            assert options == {"modelPath": "m", "runtimePath": "r"}
            events.append("checked")
            warm.model = None
            return False

        warm.revalidate.side_effect = revalidate

    def capture(kind, **payload):
        events.append(kind)
        if "checked" in events and kind in ("follow-idle", "follow-stopped"):
            assert not payload["diarizerWarmed"]

    prefixes = {}
    session_follower.run_follow_loop(
        object(),
        Path("/nonexistent"),
        dict(
            directory="/tmp/x",
            model="whistle@" + "a" * 64,
            diarization=dict(modelPath="m", runtimePath="r"),
            liveSpeakers=dict(diarize=enabled, voiceprints=False),
        ),
        capture,
        reader=ScriptedReader({}, [send(name) if name else None for name in script]),
        detector=object(),
        prefix_store=prefixes,
        warm_diarizer=warm,
    )
    assert events == [*expected, "follow-stopped"]
    if script[-1] in ("stop", "late-stop"):
        assert prefixes == follower.export_prefixes.return_value
        warm.close.assert_not_called()


def test_follow_loop_has_no_live_speakers_without_d24(monkeypatch):
    pytest.importorskip("numpy")
    from zirmeto import session_follower

    seen = {}

    class FakeFollower:
        def __init__(self, *_a, live_speakers=False, **_kw):
            seen["live"] = live_speakers
            self.tracks = {}
            self.segments_decoded = 0

        def refresh(self):
            pass

        def step(self):
            return False

        def all_drained(self):
            return False

        def export_prefixes(self):
            return {}

        def close_diarization_staging(self):
            pass

        def ready_for_diarizer_warm(self):
            return False

    monkeypatch.setattr(session_follower, "SessionFollower", FakeFollower)
    emitted = []
    session_follower.run_follow_loop(
        object(),
        Path("/nonexistent"),
        dict(directory="/tmp/x", model="whistle@" + "a" * 64, liveSpeakers=dict(diarize=True)),
        lambda kind, **payload: emitted.append((kind, payload)),
        reader=ScriptedReader({}, [None, {"type": "follow-stop", "drain": False}]),
        detector=object(),
        prefix_store={},
    )
    assert seen["live"] is False and "liveSpeakers" not in emitted[-1][1]


def test_whistle_client_sends_follow_live_and_live_speaker_options():
    from zirmeto.whistle_client import WhistleClient

    class Pipe:
        def __init__(self):
            self.lines = []

        def write(self, data):
            self.lines.append(json.loads(data))

        def flush(self):
            pass

    client = WhistleClient.__new__(WhistleClient)
    client.worker_name = "Whistle"
    client.process = type("P", (), {"stdin": Pipe(), "poll": lambda self: None})()
    client.cancelled = threading.Event()
    client._process_lock = threading.Lock()
    client.set_live_speakers(True, True)
    client.set_live_speakers(False, True)  # prints never run without speakers
    assert client.process.stdin.lines == [
        {"type": "follow-live", "diarize": True, "voiceprints": True},
        {"type": "follow-live", "diarize": False, "voiceprints": False},
    ]
    client.process.stdin.lines.clear()
    client.live_speakers = dict(diarize=True, voiceprints=False)
    client.start_follow("/tmp", "whistle@" + "a" * 64, diarization=dict(modelPath="m"))
    client.start_follow("/tmp", "whistle@" + "a" * 64)  # no D24, no live speakers
    first, second = client.process.stdin.lines
    assert first["liveSpeakers"] == dict(diarize=True, voiceprints=False)
    assert "liveSpeakers" not in second


@pytest.mark.parametrize(("first", "second"), [("tab", "system"), ("system", "tab"), ("tab", "tab")])
def test_mixed_source_handoff_buffers_replacement_while_previous_track_drains(tmp_path, first, second):
    np = pytest.importorskip("numpy")
    from fake_follow_worker import DeterministicDetector, DeterministicRecognizer

    from zirmeto.recording_session import RecordingSession
    from zirmeto.session_follower import SessionFollower

    session = RecordingSession(tmp_path, "Live source switch", source="chromium")
    follower = SessionFollower(
        session.directory,
        DeterministicRecognizer("whistle"),
        "whistle@" + "a" * 64,
        DeterministicDetector(),
        on_cache_entry=lambda _entry: None,
        on_segment=lambda _segment: None,
        live_speakers=True,
    )
    pcm = (9000 * np.sin(np.arange(48000) * (2 * np.pi * 440 / 48000))).astype("<i2").tobytes()

    def append(track, kind, start):
        session.add_track(track, None, kind, 48000, 1)
        for i in range(6):
            session.append(track, pcm, start + i * 1000)
        session.checkpoint()

    append("first", first, 0)
    follower.refresh()
    old = follower.live_window()
    assert old is not None
    assert follower.step()
    session.end_track("first")
    append("second", second, 5000)
    follower.refresh()
    new = follower.tracks["second"].live_window
    assert new is not None
    while follower.step():
        pass
    assert old.ended and new.end > 0
    assert follower.live_window() is old
    engine, events, model, _, _ = engine_for([[turn(0, 5000, 0)]] * 2, voices=False)
    drain_engine(engine, old)
    assert follower.live_window() is new
    session.finish()
    follower.refresh()
    while follower.step():
        pass
    drain_engine(engine, follower.live_window())
    assert len(model.calls) == 2
    assert [p["track"] for kind, p in events if kind == "follow-speakers"] == ["first", "second"]


def test_session_follower_taps_the_mixed_track_and_labels_segments(tmp_path):
    np = pytest.importorskip("numpy")
    from fake_follow_worker import DeterministicDetector, DeterministicRecognizer

    from zirmeto.recording_session import RecordingSession
    from zirmeto.session_follower import SessionFollower

    session = RecordingSession(tmp_path, "Live speakers", source="chromium")
    session.add_track("microphone", None, "microphone", 48000, 1, filename="track-microphone.wav")
    session.add_track("remote-1", "Alex Doe", "remote", 48000, 1, label_source="dom")
    session.add_track("system", None, "system", 48000, 1, filename="track-system.wav")
    rate = 48000
    t = np.arange(rate, dtype=np.float64) / rate
    tone = np.clip(np.round(0.3 * np.sin(2 * np.pi * 440 * t) * 32767), -32768, 32767).astype("<i2")
    pcm = np.concatenate([tone, np.zeros(int(rate * 0.8), dtype="<i2")] * 3).tobytes()
    for track in ("microphone", "remote-1", "system"):
        for offset in range(0, len(pcm), rate):
            session.append(track, pcm[offset : offset + rate], (offset // 2) * 1000.0 / rate)
    session.checkpoint()
    session.finish()

    placed = []
    follower = SessionFollower(
        session.directory,
        DeterministicRecognizer("whistle"),
        "whistle@" + "a" * 64,
        DeterministicDetector(),
        on_cache_entry=lambda _entry: None,
        on_segment=placed.append,
        live_speakers=True,
    )
    follower.refresh()
    while follower.step():
        pass
    window = follower.live_window()
    # The one mixed track D24 would diarize: system audio, not the named participant or the mic.
    assert window is not None and window.track_id == "system"
    assert window.end > 0 and window.ended
    by_track = {}
    for segment in placed:
        by_track.setdefault(segment["track"], []).append(segment)
    assert set(by_track) == {"microphone", "remote-1", "system"}
    assert all(s.get("name") == "Alex Doe" for s in by_track["remote-1"])
    assert not any("name" in s for s in by_track["microphone"] + by_track["system"])
    assert all(type(s["durationMs"]) is int and s["durationMs"] > 0 for s in placed)
    # Without live speakers nothing is tapped.
    plain = SessionFollower(
        session.directory,
        DeterministicRecognizer("whistle"),
        "whistle@" + "a" * 64,
        DeterministicDetector(),
        on_cache_entry=lambda _entry: None,
    )
    plain.refresh()
    assert plain.live_window() is None
