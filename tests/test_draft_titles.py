# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1532: zero-download titles after transcription."""

import json
import threading
import time
from concurrent.futures import CancelledError
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_library import capture, write_metadata

from cassini_talk import draft_titles, local_llm, summary_models, summary_service
from cassini_talk.draft_titles import draft, filtered_language, recording_day, topics
from cassini_talk.library import LibraryScanner
from cassini_talk.meeting_rename import rename_meeting
from cassini_talk.meeting_store import read_metadata, update_metadata
from cassini_talk.transcription import REFERENCE, TranscriptionQueue

ENGLISH = (
    "Okay so the solar panel needs a new inverter. You know, you know, I mean the solar panel is old. "
    "The battery storage is fine. Yeah, we will check the battery storage and the solar panel on Friday."
)
ITALIAN = (
    "Allora, cioè, il pannello solare ha bisogno di un controllo. Va bene, va bene. "
    "Il pannello solare è vecchio, quindi vediamo l'impianto elettrico. "
    "Insomma, l'impianto elettrico e il pannello solare, diciamo."
)
GERMAN = (
    "Ich habe das nicht gesehen und wir haben das gestern besprochen. Ich habe auch keine Zeit, "
    "weil wir haben das gestern schon gemacht und ich habe das wirklich nicht verstanden."
)


@pytest.fixture
def untitled(tmp_path, monkeypatch):
    """An untitled, transcribed recording; no summary directory is set."""
    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(tmp_path))
    monkeypatch.delenv(summary_service.PREVIEW, raising=False)
    directory = capture(tmp_path).directory
    session = json.loads((directory / "session.json").read_text())
    (directory / "session.json").write_text(json.dumps(dict(session, title="")))

    def transcribed(text, **metadata):
        write_metadata(directory, **dict(dict(transcript=dict(status="done", reference=REFERENCE)), **metadata))
        items = [
            dict(speaker="mic", startMs=i * 100, endMs=i * 100 + 100, text=word) for i, word in enumerate(text.split())
        ]
        body = dict(format="cassini.words.v1", language="en", complete=True, items=items)
        (directory / "transcript.json").write_text(json.dumps(body))
        return directory

    return transcribed


def shown(directory):
    return LibraryScanner(directory.parent).scan().meetings[0].title


def no_models(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("A draft title must not look for, download or run a model")

    for module, name in (
        (summary_models, "inspect_models"),
        (summary_models, "download"),
        (local_llm, "server"),
        (local_llm, "probe"),
        (summary_service, "SummaryService"),
    ):
        monkeypatch.setattr(module, name, forbidden)


@pytest.mark.parametrize(
    "spoken, expected",
    [(ENGLISH, "solar panel · battery storage"), (ITALIAN, "pannello solare · impianto elettrico")],
)
def test_topic_title_needs_no_model(untitled, monkeypatch, spoken, expected):
    no_models(monkeypatch)
    directory = untitled(spoken)
    assert draft(directory)
    saved = read_metadata(directory)
    assert (saved["title"], saved["titleSource"], saved["titleGeneration"]) == (expected, "meeting-window", "instant")
    assert "summary" not in saved and shown(directory) == expected
    # Deterministic, and a second transcription keeps the first draft (D123).
    assert not draft(directory) and read_metadata(directory) == saved


@pytest.mark.parametrize("spoken", ["Yeah okay thanks, see you, see you, bye bye.", GERMAN])
def test_no_topic_uses_the_recording_date(untitled, spoken):
    if spoken == GERMAN:
        pytest.importorskip("numpy")  # Only the offline language classifier needs NumPy.
    directory = untitled(spoken, startedAt="2026-03-02T23:30:00-05:00", startedAtSource="user")
    assert draft(directory)
    assert read_metadata(directory)["title"] == "2026-03-02"


def test_recording_day_is_the_meetings_own_day():
    meeting = SimpleNamespace(
        started_at_user=None, recorded_at_local=None, started_at_ms=None, recording_offset_minutes=None
    )
    assert recording_day(meeting) is None
    late = 1767222000000  # 2025-12-31T23:00:00Z
    vars(meeting).update(started_at_ms=late, recording_offset_minutes=120)
    assert recording_day(meeting).isoformat() == "2026-01-01"
    meeting.recording_offset_minutes = -60
    assert recording_day(meeting).isoformat() == "2025-12-31"
    meeting.recorded_at_local = "2025-11-30T08:00:00"
    assert recording_day(meeting).isoformat() == "2025-11-30"


def test_silent_meeting_stays_untitled(untitled):
    directory = untitled("")
    assert not draft(directory)
    assert read_metadata(directory)["title"] is None


@pytest.mark.parametrize(
    "metadata",
    [
        dict(title="Mine", titleSource="user"),
        dict(title="Restored name", titleSource="meeting-window"),
        dict(title="Refined name", titleSource="meeting-window", titleGeneration="refined"),
    ],
)
def test_stored_titles_are_kept(untitled, metadata):
    directory = untitled(ENGLISH, **metadata)
    before = (directory / "meeting.json").read_bytes()
    assert not draft(directory)
    assert (directory / "meeting.json").read_bytes() == before


def test_captured_name_is_kept(untitled):
    directory = untitled(ENGLISH)
    session = json.loads((directory / "session.json").read_text())
    (directory / "session.json").write_text(json.dumps(dict(session, title="Weekly room")))
    assert not draft(directory)
    assert shown(directory) == "Weekly room"


def test_imported_names_are_kept(untitled):
    meeting = summary_service.load(untitled(ENGLISH))
    metadata = read_metadata(meeting.directory)
    assert draft_titles.untitled(meeting, metadata)
    assert not draft_titles.untitled(replace(meeting, automatic_title="Original title"), metadata)
    assert not draft_titles.untitled(meeting, dict(metadata, received=dict(originalName="Board meeting.mp3")))


@pytest.mark.parametrize("value, title", [("My name", "My name"), ("", None)])
def test_rename_or_clear_before_the_write_wins(untitled, value, title):
    directory = untitled(ENGLISH, title="Old", titleSource="user")
    # check() runs after draft() registers its cancel token and before it reads the meeting.
    assert not draft(directory, lambda: rename_meeting(directory, value))
    assert read_metadata(directory)["title"] == title


def test_rename_after_a_draft_wins(untitled):
    directory = untitled(ENGLISH)
    assert draft(directory)
    rename_meeting(directory, "My name")
    assert not draft(directory)
    saved = read_metadata(directory)
    assert saved["title"] == "My name" and saved["titleSource"] == "user" and "titleGeneration" not in saved


def test_stop_before_the_write_leaves_no_title(untitled):
    directory = untitled(ENGLISH)
    calls = []

    def check():
        calls.append(1)
        if len(calls) == 2:  # update_metadata's before_commit
            raise CancelledError

    with pytest.raises(CancelledError):
        draft(directory, check)
    assert len(calls) == 2 and read_metadata(directory)["title"] is None


def test_optional_model_refines_the_draft(untitled, monkeypatch):
    """Stage 2 still runs with an installed model, and replaces only our own draft."""
    from contextlib import nullcontext

    from test_local_summary import VALID, Fake

    from cassini_talk import local_summary

    directory = untitled(ENGLISH)
    assert draft(directory)
    fake = Fake(VALID, "Solar panel inverter replacement")
    fake.model = dict(fake.model, path=directory / "transcript.json")
    monkeypatch.setattr(summary_service.inference_gate, "embedding_slot", nullcontext)
    monkeypatch.setattr(summary_service.inference_gate, "suspended", lambda: False)
    monkeypatch.setattr(local_llm, "server", lambda model, stop: nullcontext(fake))
    monkeypatch.setattr(local_summary, "language", lambda _: "en")

    def generate():
        return summary_service.generate(
            directory, directory, "auto", True, threading.Event(), lambda: False, lambda: None, "dev"
        )

    monkeypatch.setattr(summary_models, "inspect_models", lambda *args: (None, "missing", None))
    assert generate() == "missing" and not fake.calls
    assert read_metadata(directory)["titleGeneration"] == "instant"
    monkeypatch.setattr(summary_models, "inspect_models", lambda *args: (fake.model, "", None))
    assert not generate()
    saved = read_metadata(directory)
    assert saved["title"] == "Solar panel inverter replacement" and saved["titleGeneration"] == "refined"


@pytest.mark.parametrize("broken", [False, True])
def test_queue_titles_the_meeting_before_optional_work(untitled, tmp_path, monkeypatch, broken):
    no_models(monkeypatch)
    directory = untitled("", transcript=dict(status="none", reference=None))
    (directory / "transcript.json").unlink()
    if broken:
        monkeypatch.setattr(draft_titles, "topics", lambda _: 1 / 0)
    finished, seen = threading.Event(), []

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        def start(self):
            return self

        def close(self):
            pass

        def process_tracks(self, tracks, notify):
            notify(dict(type="planned", etaMinutes=0, segments=1))
            words = [dict(startMs=i * 10, endMs=i * 10 + 10, text=word) for i, word in enumerate(ENGLISH.split()[:25])]
            notify(
                dict(type="progress", trackId=tracks[0]["id"], trackOrder=0, language="en", etaMinutes=0, words=words)
            )
            return dict(diagnostics=[])

    queue = TranscriptionQueue(
        lambda _: None,
        lambda _: finished.set(),
        client_factory=Client,
        bundle=tmp_path,
        transcribed=lambda path: seen.append(read_metadata(path)["title"]),
    )
    try:
        assert queue.enqueue(directory)
        assert finished.wait(30)
    finally:
        queue.close()
    title = None if broken else "solar panel"
    assert seen == [title]
    saved = read_metadata(directory)
    assert saved["title"] == title and saved["transcript"]["status"] == "done" and saved["error"] is None


def test_topics_divide_at_filler_turns_and_punctuation():
    assert topics(["kind of like", "you know you know", "va bene va bene"]) == []
    assert topics(["Solar", "panel", "Solar", "panel"]) == []
    assert topics(["solar, panel. solar, panel"]) == []
    assert topics(["solar the panel solar the panel"]) == []
    assert topics(["test test test test"]) == []
    assert topics(["don't panic don't panic"]) == []
    assert topics(["Solar Panel", "solar panel", "SOLAR PANEL"]) == ["Solar Panel"]
    assert topics(["l'intelligenza artificiale", "dell’intelligenza artificiale"]) == ["intelligenza artificiale"]
    assert topics(["AI policy, ai, AI policy"]) == ["AI policy"]
    # The second topic shares no word with the first; ties keep the first one said.
    assert topics(["solar panel, panel repair, roof access"] * 2) == ["solar panel", "roof access"]


def test_supported_and_short_transcripts_allow_topics():
    assert filtered_language([ENGLISH]) and filtered_language([ITALIAN]) and filtered_language([ENGLISH, ITALIAN])
    assert filtered_language(["Solar"])


def test_unfiltered_language_is_recognised():
    pytest.importorskip("numpy")
    assert not filtered_language([GERMAN])


def test_long_transcripts_stay_linear():
    def cost(words):
        turn = " ".join(
            f"topic{chr(97 + i % 26)}{chr(97 + i // 26 % 26)}{chr(97 + i // 676 % 26)}" for i in range(words)
        )
        best = float("inf")
        for _ in range(3):
            start = time.thread_time()
            topics([turn])
            best = min(best, time.thread_time() - start)
        return best

    # 100k words is an 11-hour meeting. Linear work doubles; quadratic work would quadruple.
    assert cost(100_000) < 3 * cost(50_000)


def test_generated_title_renames_the_published_file(tmp_path, monkeypatch):
    from test_library_edits import simple_session

    from cassini_talk.library_v2 import finalize

    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(tmp_path))
    sid, directory = simple_session(tmp_path, 0.1, title="")
    finalize.finalize(tmp_path, sid, zone="Europe/Rome")
    items = [dict(speaker="me", startMs=0, endMs=50, text=word) for word in ENGLISH.split()]
    body = dict(format="cassini.words.v1", language="en", complete=True, items=items)
    (directory / "transcript.json").write_text(json.dumps(body))
    update_metadata(directory, transcript=dict(status="done", reference=REFERENCE), transcript_body=body)
    assert draft(directory)
    (meeting,) = LibraryScanner(tmp_path).scan().meetings
    assert meeting.title == "solar panel · battery storage" and meeting.title in meeting.audio_file.name
    assert meeting.automatic_title is None and len(list(tmp_path.glob("*.opus"))) == 1
