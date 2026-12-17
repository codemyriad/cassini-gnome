# SPDX-License-Identifier: GPL-3.0-or-later
"""D118 (D-1368): who is speaking in "Transcript so far" while a meeting records.

HARMONY §3.1 gives desktop two tiers behind one display:

- Tier 1 (zero ML): every recognised line already knows its capture track, so
  it is labelled at once from session.json: the microphone is "You", a Browser
  Companion participant track carries the name the call showed, and system or
  other unseparated remote audio is "Others".
- Tier 2 (mixed audio): on the one mixed track a meeting has (system audio, a
  shared tab, or a sole room microphone), the speech child runs the D24
  Sortformer model over rolling windows and opportunistic CAM++ prints. Each
  window's local speaker numbers are stitched onto stable live ids by how much
  they overlap the previous window, so a line reads "Speaker 1", "Speaker 2", …
  and becomes "Alex" in place once a print matches a saved voice.

The live speakers are a preview, like the lines. Windowed diarization is not
batch-equivalent to D24's whole-group pass, so Stop never publishes it
(`batch_equivalent`): it reruns D24 offline while keeping the live ASR cache.

Pure and gi-free (the speech child imports it too); the clock never appears.
"""

from __future__ import annotations

import unicodedata
from bisect import bisect_left, bisect_right
from dataclasses import dataclass

# Rolling window and hop of the live Sortformer pass, in 16 kHz samples. The
# overlap (window − hop) is what ties one window's speakers to the next.
RATE = 16000
WINDOW_SAMPLES = 28 * RATE
HOP_SAMPLES = 14 * RATE
# A window shorter than this is not worth a model call (D24 skips < 0.2 s; a
# meaningful speaker split needs a few seconds).
MIN_WINDOW_SAMPLES = 4 * RATE
# Overlap below which a window speaker is not the same live speaker as before.
MIN_LINK_MS = 500
# Clean speech a live speaker needs before a CAM++ print is taken (D25 MIN_SECONDS).
MIN_PRINT_MS = 4000
# At most this much speech goes into one live print (D25 MAX_SECONDS).
MAX_PRINT_MS = 45000
# Edge trim of each turn before it is used for a print (D25 EDGE_TRIM_MS).
EDGE_TRIM_MS = 200
# Live turns kept per recording; older ones are dropped first (11-hour meetings).
MAX_TURNS = 20000
# Distinct live speakers per window the app accepts (Sortformer emits at most 4).
MAX_SPEAKERS = 8
# Live voice prints one recording keeps for joint matching (one per live speaker).
MAX_PRINTS = 64

# Track kinds that are a single person on this computer.
OWN_KINDS = frozenset(("microphone", "local"))
# Track kinds whose audio may hold several remote voices.
MIXED_KINDS = frozenset(("system", "remote", "tab", "media", "application"))

LIVE_STATE_FORMAT = "cassini.live-diarization.v1"


def _clean_label(value: str) -> str:
    text = "".join(c for c in value[:4096] if unicodedata.category(c) not in ("Cc", "Cf"))
    return " ".join(text.split())[:200]


def participant_name(row) -> str | None:
    """D-1220: the participant name a browser track's `dom` label carries, or None.

    Only `labelSource: "dom"` labels name a person; browser labels are track ids
    and device labels are the recorder's own Me/The others.
    """
    if not isinstance(row, dict):
        return None
    label, kind = row.get("label"), row.get("kind")
    if row.get("labelSource") != "dom" or kind in (*OWN_KINDS, "system") or not isinstance(label, str):
        return None
    return _clean_label(label) or None


@dataclass(frozen=True)
class SpeakerLabel:
    """What one live line shows: a stable key, the text, and its colour slot (0 = provisional)."""

    key: str
    text: str
    provisional: bool = False


def track_label(track: str, kind: str, name: str = "") -> SpeakerLabel:
    """Tier 1: the zero-ML label of a line from its capture track (HARMONY §3.1)."""
    from .strings import text

    if kind in OWN_KINDS:
        return SpeakerLabel("me", text("live.speaker.you"))
    if name and kind not in OWN_KINDS and kind != "system":
        return SpeakerLabel("track-" + track, name)
    return SpeakerLabel("others", text("live.speaker.others"))


def speaker_label(segment, speakers=None) -> SpeakerLabel:
    """Tier 2 when the live diarization placed the line, else Tier 1."""
    if speakers is not None:
        end = segment.session_ms + max(0, getattr(segment, "duration_ms", 0))
        found = speakers.speaker_at(segment.track, segment.session_ms, end)
        if found is not None:
            from .strings import text

            name = speakers.names.get((segment.track, found))
            if name:
                return SpeakerLabel(f"{segment.track}~{found}", name)
            return SpeakerLabel(
                f"{segment.track}~{found}", text("common.speaker.unnamed", n=found + 1), provisional=True
            )
    return track_label(segment.track, getattr(segment, "kind", ""), getattr(segment, "name", ""))


class WindowStitcher:
    """Maps each window's local speakers onto stable live ids (first heard, first numbered).

    Windows arrive in order and overlap. A window speaker takes the live id it
    overlaps most (at least MIN_LINK_MS) in the turns already committed; ties go
    to the lower id, and two window speakers never take the same id. Anyone else
    is a new live speaker. Only the part of a window after what was already
    committed is committed, so lines already labelled keep their speaker.
    """

    def __init__(self):
        self.speakers = 0
        self.reset_window()

    def reset_window(self) -> None:
        """Forget overlap at a source discontinuity. Already published speaker IDs stay reserved."""
        self.turns: list[tuple[int, int, int]] = []  # (start_ms, end_ms, live id), by start
        self.committed_ms = 0
        self.mapping: dict[int, int] = {}  # The last window's local speaker -> live id

    def stitch(self, window_turns, window_start_ms: int, window_end_ms: int) -> list[tuple[int, int, int]]:
        """Commit one window's turns (absolute ms, local `speaker`) and return the new ones."""
        rows = []
        for turn in window_turns:
            try:
                start, end, local = int(turn["startMs"]), int(turn["endMs"]), int(turn["speaker"])
            except (KeyError, TypeError, ValueError):
                continue
            start, end = max(start, window_start_ms), min(end, window_end_ms)
            if end > start and 0 <= local < MAX_SPEAKERS:
                rows.append((start, end, local))
        overlaps: dict[tuple[int, int], int] = {}
        for start, end, local in rows:
            if start >= self.committed_ms:
                continue
            for c_start, c_end, live in self._committed_between(start, min(end, self.committed_ms)):
                shared = min(end, c_end, self.committed_ms) - max(start, c_start)
                if shared > 0:
                    overlaps[(local, live)] = overlaps.get((local, live), 0) + shared
        mapping: dict[int, int] = {}
        taken: set[int] = set()
        for (local, live), shared in sorted(overlaps.items(), key=lambda item: (-item[1], item[0][1], item[0][0])):
            if shared < MIN_LINK_MS or local in mapping or live in taken:
                continue
            mapping[local] = live
            taken.add(live)
        fresh = []
        for start, end, local in sorted(rows):
            start = max(start, self.committed_ms)
            if end <= start:
                continue
            if local not in mapping:
                mapping[local] = self.speakers
                self.speakers += 1
            fresh.append((start, end, mapping[local]))
        self.turns.extend(fresh)
        self.mapping = mapping
        self.committed_ms = max(self.committed_ms, window_end_ms)
        # Only turns that can still overlap a later window are needed for linking.
        horizon = self.committed_ms - WINDOW_SAMPLES * 1000 // RATE
        if self.turns and self.turns[0][1] < horizon:
            self.turns = [turn for turn in self.turns if turn[1] >= horizon]
        return fresh

    def _committed_between(self, start: int, end: int):
        return [turn for turn in self.turns if turn[0] < end and turn[1] > start]


def print_pieces(turns, speaker: int, *, limit_ms: int = MAX_PRINT_MS) -> list[tuple[int, int]]:
    """Clean (start, end) ms of *speaker* in *turns*: trimmed, without anyone else talking over it."""
    others = sorted((s, e) for s, e, who in turns if who != speaker)
    pieces, total = [], 0
    for start, end, who in sorted(turns):
        if who != speaker:
            continue
        start, end = start + EDGE_TRIM_MS, end - EDGE_TRIM_MS
        cuts = [(max(start, s), min(end, e)) for s, e in others if s < end and e > start]
        cursor = start
        for left, right in cuts:
            if left > cursor:
                pieces.append((cursor, left))
            cursor = max(cursor, right)
        if end > cursor:
            pieces.append((cursor, end))
    result = []
    for start, end in pieces:
        if end - start < 1:
            continue
        take = min(end - start, limit_ms - total)
        if take <= 0:
            break
        result.append((start, start + take))
        total += take
    return result


class LiveSpeakers:
    """Live speaker turns and names of one recording (app side; guarded by LiveTranscripts' lock)."""

    def __init__(self):
        self.revision = 0
        self._starts: dict[str, list[int]] = {}
        self._turns: dict[str, list[tuple[int, int, int]]] = {}
        self.names: dict[tuple[str, int], str] = {}
        self.voices: dict[tuple[str, int], str] = {}
        self.prints: dict[tuple[str, int], tuple[float, ...]] = {}
        self._generation = None

    def _begin_window(self, generation, track, start):
        # A saved voice may recur after a source switch. Keep names on earlier lines,
        # but compare only speakers from the same continuous audio when matching.
        self._generation = generation
        self.voices.clear()
        self.prints.clear()
        rows = self._turns.get(track)
        if not rows:
            return False
        # A rewind replaces this track from the start of the new input, including silence.
        kept = [(left, min(right, start), live) for left, right, live in rows if left < start]
        self._turns[track] = kept
        self._starts[track] = [left for left, _, _ in kept]
        retained = {live for _, _, live in kept}
        for key in list(self.names):
            if key[0] == track and key[1] not in retained:
                del self.names[key]
        return kept != rows

    def add_turns(self, track: str, turns, *, generation=None, start=0) -> bool:
        added = False
        if generation != self._generation:
            added = self._begin_window(generation, track, start)
        rows = self._turns.setdefault(track, [])
        starts = self._starts.setdefault(track, [])
        for turn in turns:
            if not isinstance(turn, (list, tuple)) or len(turn) != 3:
                continue
            start, end, live = turn
            if not all(type(value) is int for value in (start, end, live)):
                continue
            if not (0 <= start < end and 0 <= live < 4096):
                continue
            index = bisect_right(starts, start)
            starts.insert(index, start)
            rows.insert(index, (start, end, live))
            added = True
        if len(rows) > MAX_TURNS + MAX_TURNS // 8:
            # Trim in batches so a full store stays amortised O(1) per turn.
            del rows[: len(rows) - MAX_TURNS]
            del starts[: len(starts) - MAX_TURNS]
        if added:
            self.revision += 1
        return added

    def add_print(self, track: str, live: int, embedding, *, generation=None) -> dict | None:
        """Return the competing prints in the current window generation."""
        if generation != self._generation:
            return None
        key = (track, live)
        if key not in self.prints and len(self.prints) >= MAX_PRINTS:
            return None
        self.prints[key] = tuple(embedding)
        return dict(self.prints)

    def set_voice_names(self, assigned, *, generation=None) -> bool:
        """Name live speakers from one joint saved-voice match: {(track, live): (name, voice id)}.

        Within the current continuous source, remove stale matches and use a voice at most once.
        """
        if generation != self._generation:
            return False
        wanted, used = {}, set()
        for key, (name, voice_id) in sorted(assigned.items()):
            name = _clean_label(name) if isinstance(name, str) else ""
            if name and voice_id not in used:
                wanted[key] = (name, voice_id)
                used.add(voice_id)
        current = {key: (self.names[key], voice) for key, voice in self.voices.items() if key in self.names}
        if wanted == current:
            return False
        for key in current:
            self.names.pop(key, None)
            self.voices.pop(key, None)
        for key, (name, voice_id) in wanted.items():
            self.names[key] = name
            self.voices[key] = voice_id
        self.revision += 1
        return True

    def snapshot(self) -> LiveSpeakersSnapshot:
        return LiveSpeakersSnapshot(
            self.revision,
            {track: (tuple(self._starts[track]), tuple(rows)) for track, rows in self._turns.items()},
            dict(self.names),
        )


@dataclass(frozen=True)
class LiveSpeakersSnapshot:
    """An immutable copy a reader (the GTK view) labels lines from."""

    revision: int
    turns: dict
    names: dict

    def speaker_at(self, track: str, start_ms: int, end_ms: int) -> int | None:
        """The live speaker with the most speech in [start_ms, end_ms), else the one covering start_ms."""
        found = self.turns.get(track)
        if not found:
            return None
        starts, rows = found
        end_ms = max(end_ms, start_ms + 1)
        # Turns are short; look back far enough to reach a long one that started earlier.
        first = max(0, bisect_left(starts, start_ms - 120_000))
        last = bisect_left(starts, end_ms)
        shares: dict[int, int] = {}
        for start, end, live in rows[first:last]:
            shared = min(end, end_ms) - max(start, start_ms)
            if shared > 0:
                shares[live] = shares.get(live, 0) + shared
        if not shares:
            return None
        return min(shares, key=lambda live: (-shares[live], live))


def batch_equivalent(state, *, model: str, params, input_sha256: str, duration_ms: int) -> bool:
    """HARMONY §3.1 gate: may Stop publish live diarization instead of rerunning D24?

    Only a state that says it was computed over the whole timeline-aligned group
    (not windowed), with the same model, parameters, grouped-PCM hash and length,
    and a matching turns checksum. The windowed live pass never qualifies, so
    Stop always reruns D24 for now while reusing the live ASR cache.
    """
    if not isinstance(state, dict) or state.get("format") != LIVE_STATE_FORMAT:
        return False
    if state.get("windowed", True) is not False:
        return False
    turns = state.get("turns")
    if not isinstance(turns, list) or state.get("turnsSHA256") != turns_sha256(turns):
        return False
    return (
        state.get("model") == model
        and state.get("params") == params
        and state.get("inputSHA256") == input_sha256
        and state.get("durationMs") == duration_ms
    )


def turns_sha256(turns) -> str:
    import hashlib
    import json

    return hashlib.sha256(json.dumps(turns, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def window_state(*, model: str, params, turns_digest: str, turn_count: int) -> dict:
    """The state the live engine reports at Stop: always windowed, so never batch-equivalent.

    It carries a digest of the committed turns, not the turns, so an 11-hour
    meeting's report stays one small line.
    """
    return dict(
        format=LIVE_STATE_FORMAT,
        windowed=True,
        model=model,
        params=params,
        turnCount=int(turn_count),
        turnsSHA256=turns_digest,
    )
