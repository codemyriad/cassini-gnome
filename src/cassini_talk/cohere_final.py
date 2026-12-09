# SPDX-License-Identifier: GPL-3.0-or-later
"""Cassini Cohere Final v1. Integer sample decisions; no live/session state."""

from bisect import bisect_right

from . import placement
from .source_ownership import FrameMask

DEFAULT = "cohere-vad-final-v1"
PROFILE = "cohere-final-v1"
PROFILES = (DEFAULT, PROFILE)
SHORT = 64000
RATE = 16000
CAP = 384000
GAP = 24000
REASON = "cohereContextV1"


def select_profile(raw):
    """TRANSCRIPTION-PARITY §3.3: the named profile, else the default (never a failed job)."""
    return raw if raw in PROFILES else DEFAULT


def groups(spans, track, presence, offset):
    """Partition one track's existing VAD ranges. Never widen a singleton."""
    starts = [a for a, _ in presence] if presence is not None else []
    mask = FrameMask(track.get("ownershipWindows"), RATE, placement.frame(offset, RATE) / 16)
    # A mapped multi-file job may have overlapping or drifting physical sources.
    # v1 takes no new cross-segment context at all on such jobs.
    physical = track.get("spans") or ()
    discontinuous_source = len(physical) > 1 or any(p.get("ownershipWindows") is not None for p in physical)
    group = []
    for span in spans:
        a, b = span["startSample"], span["endSample"]
        if group:
            first = group[0]["startSample"]
            prev = group[-1]["endSample"]
            i = bisect_right(starts, first) - 1
            if (
                discontinuous_source
                or not 0 <= a - prev <= GAP
                or b - first > CAP
                or min(prev - group[-1]["startSample"], b - a) > SHORT
                or presence is not None
                and (i < 0 or presence[i][1] < b)
                or mask.sections(first, b - first) != [(0, b - first)]
            ):
                yield group
                group = []
        group.append(span)
    if group:
        yield group


def accept(words, parts, offset):
    """Reject empty, excessively dense, looping, or newly gap-centered joined output."""
    duration = parts[-1]["endSample"] - parts[0]["startSample"]
    if not words or len(words) * RATE > 8 * duration:
        return False
    origin = placement.frame(offset, RATE)
    gaps = [(a["endSample"], b["startSample"]) for a, b in zip(parts[:-1], parts[1:], strict=True)]
    tokens = []
    for word in words:
        mid = 8 * (word["startMs"] + word["endMs"]) - origin
        if any(a <= mid < b for a, b in gaps):
            return False
        tokens.append(word["text"])
    # Eight or more consecutive identical word records in a periodic run;
    # retain legitimate short repetitions. Exact, case/punctuation-sensitive.
    for width in (1, 2, 3, 4):
        run = width
        for i in range(width, len(tokens)):
            run = run + 1 if tokens[i] == tokens[i - width] else width
            if run >= max(8, 4 * width):
                return False
    return True
