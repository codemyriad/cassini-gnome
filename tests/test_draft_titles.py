# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1532: zero-download titles after transcription."""

import hashlib
import json
import os
import runpy
import subprocess
import sys
import threading
import time
from concurrent.futures import CancelledError
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_library import capture, write_metadata

from cassini_talk import draft_titles, library_location, local_llm, summary_models, summary_service
from cassini_talk.draft_titles import draft, recording_day, topics, transcript_language
from cassini_talk.library import LibraryScanner
from cassini_talk.meeting_rename import rename_meeting
from cassini_talk.meeting_store import read_metadata, update_metadata
from cassini_talk.portable import Word
from cassini_talk.transcription import REFERENCE, TranscriptionQueue

# codemyriad/cassini-ux vectors/titles, vendored byte for byte.
VECTORS = Path(__file__).parent / "ux/titles"
UX_COMMIT = "1f37546b009465c417cc426b8363296587002212"
PINS = {
    "cases.json": "17e4c9da759ede27af66c079444171e76fee615ca5fd24e400aa696bd2d5981e",
    "stop.json": "f2a467a7a0b381b247a3a18f8c221c446134a56e194c771b7ebac45a53e3dfeb",
    "verify.py": "ef630a822130cac7c8260ef6ed765f52f83899ee8c82c1fee64ddb002cf66d56",
}
ORACLE = runpy.run_path(str(VECTORS / "verify.py"))
CASES = json.loads((VECTORS / "cases.json").read_text(encoding="utf-8"))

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

    def transcribed(text, language="en", **metadata):
        write_metadata(directory, **dict(dict(transcript=dict(status="done", reference=REFERENCE)), **metadata))
        items = [
            dict(speaker="mic", startMs=i * 100, endMs=i * 100 + 100, text=word) for i, word in enumerate(text.split())
        ]
        body = dict(format="cassini.words.v1", language=language, complete=True, items=items)
        (directory / "transcript.json").write_text(json.dumps(body))
        return directory

    return transcribed


def vectors(group):
    return [pytest.param(case["input"], case["expected"], id=case["id"]) for case in CASES[group]]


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


@pytest.fixture
def competing(monkeypatch):
    """Run work on another thread until it finishes or has to wait for Library routing."""
    routing, threads, errors = library_location.routing, {}, []

    def observed():
        if settled := threads.get(threading.current_thread()):
            if library_location._LOCAL_LOCK.acquire(blocking=False):
                library_location._LOCAL_LOCK.release()
            else:
                settled.set()
        return routing()

    def start(work):
        settled = threading.Event()

        def run():
            try:
                work()
            except BaseException as error:
                errors.append(error)
            finally:
                settled.set()

        thread = threading.Thread(target=run, daemon=True)
        threads[thread] = settled
        thread.start()
        assert settled.wait(30)

    def finish():
        for thread in threads:
            thread.join(30)
            assert not thread.is_alive()
        assert not errors

    monkeypatch.setattr(library_location, "routing", observed)
    return SimpleNamespace(start=start, finish=finish)


def test_vectors_and_stop_list_are_the_shared_ones():
    for name, digest in PINS.items():
        assert hashlib.sha256((VECTORS / name).read_bytes()).hexdigest() == digest, (name, UX_COMMIT)
    assert draft_titles.STOP_LISTS.read_bytes() == (VECTORS / "stop.json").read_bytes()
    assert ORACLE["STOP"] == draft_titles.STOP
    assert "'cassini_talk/title-stop.json'" in (VECTORS.parents[2] / "src/meson.build").read_text()
    assert {group: len(cases) for group, cases in CASES.items()} == dict(drafts=30, writes=28, budgets=8)
    assert ORACLE["verify"]() == 66


@pytest.mark.parametrize("case, expected", vectors("drafts"))
def test_shared_draft_vectors(case, expected):
    # A GNOME turn stores its speaker apart from its words, so no label reaches the title code.
    lines = list(ORACLE["spoken"](case["text"]))
    words = [Word(f"s{i}", i, i, word) for i, line in enumerate(lines) for word in line.split()]
    speakers = [SimpleNamespace(id=f"s{i}", name="Alex", background=False) for i in range(len(lines))]
    meeting = SimpleNamespace(
        words=words, speakers=speakers, started_at_user=None, recorded_at_local=case["day"] + "T09:00:00"
    )
    value = draft_titles.title(meeting, case.get("language"))
    if not topics(lines, case.get("language")):
        # A captured room is already the automatic title here (D123), so a draft adds only the day.
        assert value == case["day"]
        value = " · ".join(filter(None, (" ".join(case["room"].split()), value)))
    assert value == expected


@pytest.mark.parametrize("case, expected", vectors("writes"))
def test_shared_write_vectors(untitled, monkeypatch, case, expected):
    """Each case runs through the real draft or summary write. Only its text and model gate are given."""
    from contextlib import nullcontext

    from cassini_talk import local_summary

    current = dict(case["current"])
    automatic = current.pop("automaticTitle", None)
    directory = untitled(ENGLISH, **current)
    if automatic:
        session = json.loads((directory / "session.json").read_text())
        (directory / "session.json").write_text(json.dumps(dict(session, title=automatic)))
    if case["stage"] == "instant":
        monkeypatch.setattr(draft_titles, "title", lambda *_: case["candidate"])
        # Stale work: a rename or clear between scheduling and the write.
        check = (lambda: None) if case["fresh"] else (lambda: summary_service.cancel_titles(directory))
        assert draft(directory, check) == (expected is not None)
    else:
        usable = ORACLE["eligible"](**case["model"])
        model = dict(id="test", path=directory / "transcript.json")
        token = threading.Event()
        if not case["fresh"]:
            token.set()
        monkeypatch.setattr(
            summary_models, "inspect_models", lambda *_: (model, "", None) if usable else (None, "missing", None)
        )
        monkeypatch.setattr(summary_service.inference_gate, "embedding_slot", nullcontext)
        monkeypatch.setattr(summary_service.inference_gate, "suspended", lambda: False)
        monkeypatch.setattr(local_llm, "server", lambda *_: nullcontext())
        monkeypatch.setattr(
            local_summary, "generate", lambda *_, **__: dict(summary="Notes", title=case["candidate"], tier="low-ram")
        )
        reason = summary_service.generate(
            directory, directory, "auto", False, threading.Event(), lambda: False, lambda: None, "dev", token
        )
        assert reason == ("" if usable else "missing")
    saved = read_metadata(directory)
    if expected is None:
        assert (saved["title"], saved["titleSource"]) == (current["title"], current["titleSource"])
    else:
        assert {key: saved.get(key) for key in expected} == expected


@pytest.mark.parametrize("case, expected", vectors("budgets"))
def test_shared_budget_vectors(case, expected):
    # GNOME pins its one title-only model, so no app code classifies a size. This checks the pinned contract.
    assert ORACLE["budget"](**case) == expected


@pytest.mark.parametrize(
    "spoken, language, expected",
    [
        (ENGLISH, "en", "solar panel · battery storage"),
        (ENGLISH, "en-GB", "solar panel · battery storage"),
        (ITALIAN, "it_IT", "pannello solare · impianto elettrico"),
        (ENGLISH, "und", "solar panel · battery storage"),
        (ENGLISH, None, "solar panel · battery storage"),
    ],
)
def test_topic_title_needs_no_model(untitled, monkeypatch, spoken, language, expected):
    no_models(monkeypatch)
    directory = untitled(spoken, language)
    assert draft(directory)
    saved = read_metadata(directory)
    assert (saved["title"], saved["titleSource"], saved["titleGeneration"]) == (expected, "meeting-window", "instant")
    assert "summary" not in saved and shown(directory) == expected
    # Deterministic, and a second transcription keeps the first draft (D123).
    assert not draft(directory) and read_metadata(directory) == saved


@pytest.mark.parametrize(
    "spoken, language",
    [
        ("Yeah okay thanks, see you, see you, bye bye.", "en"),
        (GERMAN, "de-DE"),
        (GERMAN, "und"),
        (ENGLISH, "de-DE"),  # The stored language wins over the words.
    ],
)
def test_no_topic_uses_the_recording_date(untitled, spoken, language):
    directory = untitled(spoken, language, startedAt="2026-03-02T23:30:00-05:00", startedAtSource="user")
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


@pytest.mark.parametrize("zone", ["Asia/Tokyo", "America/Los_Angeles"])
def test_recording_day_without_an_offset_is_the_utc_day(monkeypatch, zone):
    meeting = SimpleNamespace(
        started_at_user=None,
        recorded_at_local=None,
        started_at_ms=1767222000000,  # 2025-12-31T23:00:00Z, already 2026 in Tokyo
        recording_offset_minutes=None,
    )
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", zone)
            time.tzset()
            assert recording_day(meeting).isoformat() == "2025-12-31"
            meeting.started_at_ms += 2 * 3600 * 1000  # 2026-01-01T01:00:00Z, still 2025 in Los Angeles
            assert recording_day(meeting).isoformat() == "2026-01-01"
    finally:
        time.tzset()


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
def test_rename_or_clear_during_a_draft_wins(untitled, competing, value, title):
    directory = untitled(ENGLISH)
    calls = []

    def check():
        calls.append(1)
        if len(calls) == 1:  # draft() holds its locks and has not read the meeting yet.
            competing.start(lambda: rename_meeting(directory, value))

    assert draft(directory, check)
    competing.finish()
    assert read_metadata(directory)["title"] == title


def test_cancelling_finds_the_meeting_by_any_path(tmp_path, monkeypatch):
    meeting = tmp_path / "Library/meeting"
    meeting.mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "Library")
    monkeypatch.chdir(tmp_path)
    for registered, cancelled in (
        (tmp_path / "link/meeting", meeting),
        (meeting, tmp_path / "link/meeting"),
        (meeting, "Library/../Library/meeting"),
    ):
        token = summary_service.pending_title(registered, threading.Event())
        summary_service.cancel_titles(tmp_path / "Library/other")
        assert not token.is_set()
        summary_service.cancel_titles(cancelled)
        assert token.is_set()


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


def test_title_only_model_refines_a_topic_from_the_middle_of_a_long_meeting(untitled, monkeypatch):
    """The saved draft passes the title-only gate, and centres what that model reads."""
    from contextlib import nullcontext

    from test_local_summary import Fake

    from cassini_talk import local_summary

    small_talk = "Okay, good morning. Yeah, thanks. " * 60
    directory = untitled(small_talk + ENGLISH + " " + small_talk)
    identifier = summary_models.TITLE_ID
    (directory / identifier / summary_models.PINS[identifier]["source_sha256"]).mkdir(parents=True)
    fake = Fake("Solar panel inverter")
    fake.model = dict(fake.model, id=identifier)
    monkeypatch.setattr(summary_service.inference_gate, "embedding_slot", nullcontext)
    monkeypatch.setattr(summary_service.inference_gate, "suspended", lambda: False)
    monkeypatch.setattr(summary_models, "title_status", lambda *_: summary_models.TitleStatus(True, "", fake.model))
    monkeypatch.setattr(summary_models, "title_resources", lambda *_: "")
    monkeypatch.setattr(local_llm, "server", lambda model, stop: nullcontext(fake))
    monkeypatch.setattr(local_summary, "language", lambda _: "en")

    def generate():
        return summary_service.generate(
            directory, directory, identifier, True, threading.Event(), lambda: False, lambda: None, "dev"
        )

    assert not generate() and not fake.calls  # No draft yet.
    assert draft(directory)
    assert read_metadata(directory)["title"] == "solar panel · battery storage"
    assert not generate()
    request = json.loads(fake.calls[0][1])
    assert request["draft"] == "solar panel · battery storage"
    assert "solar panel needs a new inverter" in request["evidence"] and len(request["evidence"]) == 1199
    saved = read_metadata(directory)
    assert (saved["title"], saved["titleGeneration"]) == ("Solar panel inverter", "refined")


@pytest.mark.parametrize("broken", [False, True])
def test_queue_titles_the_meeting_before_optional_work(untitled, tmp_path, monkeypatch, broken):
    no_models(monkeypatch)
    directory = untitled("", transcript=dict(status="none", reference=None))
    (directory / "transcript.json").unlink()
    if broken:
        monkeypatch.setattr(draft_titles, "topics", lambda *_: 1 / 0)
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
    assert topics(["kind of like", "you know you know", "va bene va bene"], "en") == []
    assert topics(["Solar", "panel", "Solar", "panel"], "en") == []
    assert topics(["solar, panel. solar, panel"], "en") == []
    assert topics(["solar the panel solar the panel"], "en") == []
    assert topics(["test test test test"], "en") == []
    assert topics(["don't panic don't panic"], "en") == []
    assert topics(["Solar Panel", "solar panel", "SOLAR PANEL"], "en") == ["Solar Panel"]
    assert topics(["l'intelligenza artificiale", "dell’intelligenza artificiale"], "en") == ["intelligenza artificiale"]
    assert topics(["AI policy, ai, AI policy"], "en") == ["AI policy"]
    # The second topic shares no word with the first; ties keep the first one said.
    assert topics(["solar panel, panel repair, roof access"] * 2, "en") == ["solar panel", "roof access"]


def test_filler_lengths_and_numbers_divide_pairs():
    for word in sorted(draft_titles.STOP):
        assert topics([f"green {word} energy. " * 2], "en") == [], word
    for word in ("a" * 41, "xy", "we'll", "we’ll", "123", "ai", "\u0301"):
        assert topics([f"{word} market. " * 2], "en") == [], word
    for word in ("a" * 40, "AI", "UK"):
        assert topics([f"{word} market. " * 2], "en") == [word + " market"]


def test_unknown_language_needs_forty_percent_filler():
    for language in (None, "", "und", "UND", "und-Latn", " "):
        assert topics(["The solar panels. And solar panels. The of alpha beta."], language) == ["solar panels"]
        assert topics(["The solar panels. And solar panels. The of alpha beta gamma."], language) == []
        assert topics([], language) == topics(["12. 34."], language) == []
    # The acronym "AI" is never filler, although Italian "ai" is.
    assert topics(["AI policy. AI policy."], "und") == []
    for language in ("EN", "en_US", "it-IT", "It"):
        assert topics(["solar panels. solar panels."], language) == ["solar panels"]
    for language in ("de-DE", "es", "eng", "ita"):
        assert topics(["The solar panels. The solar panels."], language) == []


def test_unicode_words_match_the_contract():
    assert topics(["cafe\u0301 nero. CAFE\u0301 NERO. caf\u00e9 nero."], "it") == ["caf\u00e9 nero"]
    assert topics(["q\u0307bit design. Q\u0307BIT DESIGN."], "en") == ["q\u0307bit design"]
    assert topics(["Hauptstraße project. HAUPTSTRASSE project."], "en") == []


def test_topics_need_neither_numpy_nor_the_language_model():
    code = (
        "import sys; sys.modules['numpy'] = None; sys.modules['cassini_talk.cohere_language'] = None\n"
        "from cassini_talk.draft_titles import topics\n"
        "assert topics(['The solar panels. The solar panels.']) == []\n"
        "assert topics(['The of solar panels. And the solar panels.']) == ['solar panels']\n"
    )
    source = str(Path(draft_titles.__file__).parents[1])
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30, env=dict(os.environ, PYTHONPATH=source))


def test_long_transcripts_stay_linear():
    def cost(words):
        turn = " ".join(
            f"topic{chr(97 + i % 26)}{chr(97 + i // 26 % 26)}{chr(97 + i // 676 % 26)}" for i in range(words)
        )
        best = float("inf")
        for _ in range(3):
            start = time.thread_time()
            topics([turn], "en")
            best = min(best, time.thread_time() - start)
        return best

    # 100k words is an 11-hour meeting. Linear work doubles; quadratic work would quadruple.
    assert cost(100_000) < 3 * cost(50_000)


@pytest.mark.parametrize(
    "language, expected",
    [("en-GB", "solar panel · battery storage"), ("de-DE", None), (None, "solar panel · battery storage")],
)
def test_generated_title_renames_the_published_file(tmp_path, monkeypatch, language, expected):
    from test_library_edits import simple_session

    from cassini_talk.library_v2 import finalize

    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(tmp_path))
    sid, directory = simple_session(tmp_path, 0.1, title="")
    finalize.finalize(tmp_path, sid, zone="Europe/Rome")
    items = [dict(speaker="me", startMs=0, endMs=50, text=word) for word in ENGLISH.split()]
    body = dict(format="cassini.words.v1", language=language, complete=True, items=items)
    update_metadata(directory, transcript=dict(status="done", reference=REFERENCE), transcript_body=body)
    # The shown words come from the published file, so their language does too.
    (directory / "transcript.json").write_text(json.dumps(dict(body, language="fr")))
    assert transcript_language(summary_service.load(directory)) == language
    assert draft(directory)
    (meeting,) = LibraryScanner(tmp_path).scan().meetings
    expected = expected or recording_day(meeting).isoformat()
    assert meeting.title == expected and meeting.title in meeting.audio_file.name
    assert meeting.automatic_title is None and len(list(tmp_path.glob("*.opus"))) == 1


@pytest.fixture
def moving(tmp_path, monkeypatch):
    """An untitled, transcribed, published meeting with a Library Move requested."""
    from test_library_edits import simple_session

    from cassini_talk.library_v2 import finalize

    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    monkeypatch.setenv("CASSINI_LIBRARY_DIR", str(old))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    sid, source = simple_session(old, 0.1, title="")
    finalize.finalize(old, sid)
    items = [dict(speaker="me", startMs=0, endMs=50, text=word) for word in ENGLISH.split()]
    body = dict(format="cassini.words.v1", language="en", complete=True, items=items)
    update_metadata(source, transcript=dict(status="done", reference=REFERENCE), transcript_body=body)
    library_location.request(new)
    return source


@pytest.mark.parametrize("destination", ["untitled", "renamed"])
def test_draft_follows_a_published_move_that_kept_its_source(moving, monkeypatch, destination):
    """Only the destination counts, however untitled the retained source still looks."""
    from cassini_talk import library_move_pair

    class Interrupted(BaseException):
        pass

    def crash(point):
        if point == "published":
            raise Interrupted

    source = moving
    monkeypatch.setattr(library_move_pair, "CHECKPOINT", crash)
    with pytest.raises(Interrupted):
        library_location.process()
    target = library_location.owned_directory(source)
    assert source.is_dir() and target.is_dir() and target != source
    if destination != "untitled":
        rename_meeting(source, "My name")
    retained = (source / "meeting.json").read_bytes()
    assert read_metadata(source)["title"] is None
    assert draft(source) == (destination == "untitled")
    expected = {"untitled": "solar panel · battery storage", "renamed": "My name"}
    assert read_metadata(target)["title"] == expected[destination]
    assert (source / "meeting.json").read_bytes() == retained


def test_move_and_clear_after_registration_win_over_the_draft(moving, competing, monkeypatch):
    """Neither may land between registering under the old folder and writing to the new one."""
    source, register = moving, summary_service.pending_title
    moved = []

    def move_and_clear():
        library_location.process()
        target = library_location.owned_directory(source)
        moved.append((target, read_metadata(target)["title"]))
        rename_meeting(target, "My name")
        rename_meeting(target, "")

    def registered(directory, token):
        register(directory, token)
        competing.start(move_and_clear)
        return token

    monkeypatch.setattr(summary_service, "pending_title", registered)
    assert draft(source)
    competing.finish()
    ((target, title),) = moved
    assert read_metadata(target)["title"] is None
    assert target != source and title == "solar panel · battery storage"
