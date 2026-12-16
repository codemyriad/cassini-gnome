# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1532: name an untitled meeting from its own transcript, with no model and no download.

Implements Stage 1 of cassini-ux contract/TITLES.md (D123.1). title-stop.json is its
vectors/titles/stop.json byte for byte; tests/test_draft_titles.py replays the shared cases.
Only this meeting's words, language and recording day are read. Runs on a worker.
"""

import json
import re
import unicodedata
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

STOP_LISTS = Path(__file__).with_name("title-stop.json")
# Both languages divide phrases, even within a code-switched turn.
STOP = frozenset(word for words in json.loads(STOP_LISTS.read_text(encoding="utf-8")).values() for word in words)
ELISION = re.compile(r"^(?:l|d|all|dall|dell|nell|sull|c|un|quest|quell|anch|cos|com)['’]", re.I)


def stop_word(word):
    # lower(), never casefold(): the contract keeps "ß" and "SS" distinct.
    return word != "AI" and word.lower() in STOP


def tokens(turn):
    """Words of NFC text, with None wherever something other than whitespace divides them.

    A word is letters, each with any marks, joined by single internal hyphens or apostrophes.
    """
    i = 0
    while i < len(turn):
        if unicodedata.category(turn[i])[0] != "L":
            if not turn[i].isspace():
                yield None
            i += 1
            continue
        start = i
        i += 1
        while i < len(turn):
            if unicodedata.category(turn[i])[0] in "LM":
                i += 1
            elif turn[i] in "-'’" and unicodedata.category(turn[i + 1 : i + 2] or " ")[0] == "L":
                i += 2
            else:
                break
        yield turn[start:i]


def topics(turns, language=None):
    """Up to two disjoint word pairs said at least twice, most frequent first, as first spelled.

    *turns* carry no speaker label. Only English and Italian have filler lists. An unknown
    language qualifies when at least 40% of the words are on them.
    """
    primary = re.split("[-_]", (language or "").strip().lower(), maxsplit=1)[0]
    unknown = primary in ("", "und")
    if not unknown and primary not in ("en", "it"):
        return []
    total = hits = 0
    counts, surface = Counter(), {}
    for turn in turns:
        previous = None
        for word in tokens(unicodedata.normalize("NFC", turn)):
            if word is None:
                previous = None
                continue
            total += 1
            hits += stop_word(word)
            if article := ELISION.match(word):
                previous = None
                word = word[article.end() :]
            if (
                "'" in word
                or "’" in word
                or stop_word(word)
                or len(word) > 40
                or (len(word) < 3 and not word.isupper())
            ):
                previous = None
                continue
            if previous and previous.lower() != word.lower():
                phrase = previous + " " + word
                counts[phrase.lower()] += 1
                surface.setdefault(phrase.lower(), phrase)
            previous = word
    if unknown and not (total > 0 and 100 * hits >= 40 * total):
        return []
    # Two linear passes. Insertion order breaks ties by first occurrence.
    first = max(counts, key=counts.get, default=None)
    if first is None or counts[first] < 2:
        return []
    used = set(first.split())
    second = max((k for k in counts if counts[k] >= 2 and used.isdisjoint(k.split())), key=counts.get, default=None)
    return [surface[first]] + ([surface[second]] if second else [])


def transcript_language(meeting):
    """The language stored with the words the meeting shows: its published file's, else transcript.json's."""
    from . import portable
    from .meeting_store import transcript_snapshot

    if meeting.published_file is not None:
        embedded = portable.read_meeting(str(meeting.published_file))
        body = portable.load_body(embedded, embedded.default_transcript_id)
    else:
        body = transcript_snapshot(meeting.directory) or {}
    language = body.get("language")
    return language if isinstance(language, str) else None


def recording_day(meeting):
    """The meeting's own calendar day (D95, D112), or None.

    Without a stored offset this is the UTC day: never this device's time zone, nor the day
    the transcript finished.
    """
    for stored in (meeting.started_at_user, meeting.recorded_at_local):
        if stored:
            return datetime.fromisoformat(stored).date()
    if meeting.started_at_ms is None:
        return None
    start = datetime.fromtimestamp(meeting.started_at_ms / 1000, UTC)
    if meeting.recording_offset_minutes is None:
        return start.date()
    return (start + timedelta(minutes=meeting.recording_offset_minutes)).date()


def title(meeting, language=None):
    """Recurring topics, else the recording date.

    The contract falls back to room and date. Here a captured room or window name is the automatic
    title, which D123 never lets a draft replace, so only the date is left to add.
    """
    from .summary_service import spoken_turns

    if pairs := topics((body for _name, body in spoken_turns(meeting.words, meeting.speakers)), language):
        return " · ".join(pairs)
    day = recording_day(meeting)
    return day.isoformat() if day else ""


def untitled(meeting, metadata):
    """D123's fallback state. A received file's own name (D38.4) is an original title too."""
    from .summary_service import title_allowed

    return (
        metadata["title"] is None
        and title_allowed(meeting, metadata)
        and title_allowed(meeting)
        and not (metadata.get("received") or {}).get("originalName")
    )


def draft(directory, check=lambda: None):
    """Save an instant title for an untitled transcribed meeting. Returns whether one was saved.

    Like a rename, this holds routing and then one Library transaction, so a rename, a clear or a
    published Move lands wholly before or after it, never between finding the folder and writing.
    *check* runs under these locks and must not take routing itself.
    """
    from . import library_location as location
    from .library_edits import mutation
    from .meeting_store import read_metadata, update_metadata
    from .summary_service import eligible, load, pending_title

    with location.routing():
        directory = location.owned_directory(directory)
        cancelled = pending_title(directory, Event())
        with mutation(directory):
            check()
            # An unpublished folder moves under the metadata lock alone, so look again.
            directory = location.owned_directory(directory)
            meeting = load(directory)
            if cancelled.is_set() or not eligible(meeting):
                return False
            current = read_metadata(directory)
            if current["revision"] != meeting.metadata.get("revision") or not untitled(meeting, current):
                return False
            value = title(meeting, transcript_language(meeting))
            if not value:
                return False
            update_metadata(
                directory, before_commit=check, title=value, titleSource="meeting-window", titleGeneration="instant"
            )
            return True
