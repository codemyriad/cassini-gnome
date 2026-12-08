# SPDX-License-Identifier: GPL-3.0-or-later
"""Marked moments (cassini-ux D116, D-1289; supersedes D53.1 for marked moments).

A meeting's optional `moments` member is `[{id, atMs, label?}]`, kept sorted by
`atMs`. It lives in meeting.json and travels in the Cassini file at
`x["codemyriad.io"].meeting.moments` (MAPPING.md); it never goes into Markdown
or any other text export.

Writers (this module) always emit a non-empty UUID `id`, omit `label` when the
person gave none, drop iOS's old placeholder labels, keep unknown fields on each
item, and skip a new mark within 1 s of an existing one. Readers accept a
missing `id` (the next write assigns one) and `passthrough.moments` from
pre-D116 builds (xschema.rebuild lifts it; the next write moves it).

No gi here: the minimal-env Meson test job imports this module.
"""

import re
import uuid

DEDUPE_MS = 1000
# iOS wrote these as labels before D116; they read as "no label".
PLACEHOLDER = "Marked moment"
LEGACY_MOMENT_AT = re.compile(r"Moment at \d+:\d{2}(?::\d{2})?\Z")


def new_id():
    return str(uuid.uuid4())


def label_of(moment):
    """The person's label, or None for absent, blank and legacy placeholder labels."""
    value = moment.get("label") if isinstance(moment, dict) else None
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed or trimmed == PLACEHOLDER or LEGACY_MOMENT_AT.fullmatch(trimmed):
        return None
    return trimmed


def items(meeting):
    """The well-formed moments of a meeting.json value (or a bare list), sorted by atMs."""
    value = meeting.get("moments") if isinstance(meeting, dict) else meeting
    if not isinstance(value, list):
        return []
    usable = [
        moment
        for moment in value
        if isinstance(moment, dict) and type(moment.get("atMs")) is int and moment["atMs"] >= 0
    ]
    return sorted(usable, key=lambda moment: moment["atMs"])


def count(meeting):
    return len(items(meeting))


def normalize(moments, *, uuid_factory=new_id):
    """D116 writer form: every item gets an id, placeholder labels go, order is by atMs.

    Unknown members of each item are kept verbatim; ties keep their order.
    Idempotent once every item has an id.
    """
    normalized = []
    for moment in moments:
        identifier = moment.get("id")
        out = {"id": identifier if isinstance(identifier, str) and identifier else uuid_factory()}
        for key, value in moment.items():
            if key == "id":
                continue
            if key == "label":
                label = label_of(moment)
                if label is not None:
                    out["label"] = label
                continue
            out[key] = value
        normalized.append(out)
    normalized.sort(key=lambda moment: moment["atMs"])
    return normalized


def normalized_changes(meeting, *, uuid_factory=new_id):
    """{"moments": ...} when a write must rewrite the member into writer form, else {}.

    Absent stays absent: a meeting without `moments` never gains an empty list.
    """
    value = meeting.get("moments") if isinstance(meeting, dict) else None
    if not isinstance(value, list):
        return {}
    normalized = normalize(value, uuid_factory=uuid_factory)
    return {"moments": normalized} if normalized != value else {}


def mark(existing, at_ms, *, uuid_factory=new_id):
    """(added, moments) after marking `at_ms`; skipped when another is within 1 s."""
    at_ms = max(0, int(at_ms))
    current = normalize(existing or [], uuid_factory=uuid_factory)
    if any(abs(moment["atMs"] - at_ms) < DEDUPE_MS for moment in current):
        return False, current
    # GNOME has no label editor: a new mark carries no label (never a placeholder).
    return True, sorted([*current, {"id": uuid_factory(), "atMs": at_ms}], key=lambda item: item["atMs"])


def remove(existing, identifier):
    """The moments without the one keyed by `identifier` (unknown ids change nothing)."""
    return [moment for moment in existing or [] if not (isinstance(moment, dict) and moment.get("id") == identifier)]


def position_for(source, *, playhead_ms=None, turn_start_ms=None, recording_ms=None):
    """Where each D116 entry point marks: the turn menu its first word, the bar and shortcut the playhead."""
    if source == "turnContextMenu":
        return turn_start_ms
    if source in ("playerBar", "shortcutPlayback"):
        return playhead_ms
    if source == "recording":
        return recording_ms
    raise ValueError(f"Unknown marked-moment source: {source}")


def mark_meeting(directory, at_ms):
    """Mark one moment in a meeting's metadata; returns (added, moments). Runs off the UI thread.

    Read and write happen inside one metadata transaction, so a mark never loses
    another writer's change (title, speakers, another mark).
    """
    from .library_edits import transaction
    from .library_location import owned_directory
    from .meeting_store import read_metadata, update_metadata

    directory = owned_directory(directory)
    with transaction(directory):
        added, moments = mark(read_metadata(directory).get("moments"), at_ms)
        if added:
            update_metadata(directory, moments=moments)
        return added, moments


def remove_from_meeting(directory, identifier, *, at_ms=None):
    """Remove one moment by id; returns the remaining moments. Runs off the UI thread.

    A legacy moment that has no id yet (read from a pre-D116 file, not written
    since) is removed by its `at_ms` instead; the write gives the others ids.
    """
    from .library_edits import transaction
    from .library_location import owned_directory
    from .meeting_store import read_metadata, update_metadata

    directory = owned_directory(directory)
    with transaction(directory):
        current = read_metadata(directory).get("moments")
        if not isinstance(current, list):
            return []
        if identifier:
            kept = remove(current, identifier)
        else:
            anonymous = next(
                (m for m in current if isinstance(m, dict) and not m.get("id") and m.get("atMs") == at_ms), None
            )
            kept = [m for m in current if m is not anonymous]
        remaining = normalize(kept)
        if remaining != current:
            update_metadata(directory, moments=remaining)
        return remaining


class WordIndex:
    """Words by start time, built once per transcript, for previews at any atMs (BUG-CLASSES #1)."""

    def __init__(self, words):
        self.words = words
        order = sorted(range(len(words)), key=lambda i: words[i].start_ms)
        self._order = order
        self._starts = [words[i].start_ms for i in order]

    def preview(self, at_ms, speaker_name, *, limit=14):
        """(speaker name, words) said from `at_ms`: the word under it, then that speaker's next words."""
        from bisect import bisect_right

        if not self._order:
            return None, ""
        position = max(0, bisect_right(self._starts, at_ms) - 1)
        first = self.words[self._order[position]]
        texts = []
        for index in self._order[position : position + limit]:
            word = self.words[index]
            if word.speaker != first.speaker:
                break
            texts.append(word.text)
        return speaker_name(first.speaker), " ".join(" ".join(texts).split())
