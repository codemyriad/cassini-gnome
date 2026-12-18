# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional D28 draft bookkeeping in app-owned meeting.json, never session events."""

import os
from fractions import Fraction
from pathlib import Path

from .library_edits import mutation as transaction
from .library_files import regular
from .meeting_store import read_metadata, update_metadata
from .recording_session import METADATA_LIMIT, strict_json

MAX_INTEGER = 9007199254740991


def record_end(directory, reason, *, manifest=None):
    """Called only by the owning recorder or after a validated manual Stop."""
    if reason not in ("user", "disk", "appQuit", "error"):
        raise ValueError("Unsupported recording end reason")
    directory = Path(directory)
    if not directory.name.startswith("Recording-"):
        return False
    if not directory.exists():
        from .library_location import owned_directory

        directory = owned_directory(directory)
    if manifest is None:
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with regular(descriptor, "session.json") as (stream, info):
                if info.st_size > METADATA_LIMIT:
                    raise ValueError("Capture metadata exceeds limit")
                manifest = strict_json(stream.read(METADATA_LIMIT + 1))
        finally:
            os.close(descriptor)
    if not isinstance(manifest, dict) or manifest.get("state") not in ("completed", "interrupted"):
        return False
    if manifest.get("problemKind") not in (None, "gap"):
        reason = "error"
    ends = []
    tracks = manifest.get("tracks")
    if not isinstance(tracks, list):
        return False
    for track in tracks[:64]:
        if not isinstance(track, dict):
            continue
        frames, rate, offset = track.get("frames"), track.get("sampleRate"), track.get("startOffsetMs")
        if (
            type(frames) is not int
            or not 0 <= frames <= MAX_INTEGER
            or type(rate) is not int
            or not 8000 <= rate <= 192000
        ):
            continue
        if type(offset) not in (int, float) or not 0 <= offset <= 86400000:
            continue
        ends.append(int(Fraction(str(offset)) + Fraction(frames * 1000, rate)))
    end = dict(reason=reason)
    if ends and max(ends) <= MAX_INTEGER:
        end["atMs"] = max(ends)
    with transaction(directory):
        current = read_metadata(directory)
        details = dict(current.get("recordingDetails", {}))
        previous = dict(details.get("end", {}))
        previous.pop("atMs", None)  # Unknown current timing must not retain an older endpoint.
        end = dict(previous, **end)
        if details.get("end") == end:
            return False
        details["end"] = end
        update_metadata(directory, recordingDetails=details)
    return True


def writing_details(previous, facts):
    """Replace this attempt's known facts while retaining future additive fields."""
    details = dict(previous)
    writing = dict(details.get("writingDown", {}))
    separation = dict(writing.pop("speakerSeparation", {}))
    for key in ("status", "modelId", "modelRevision", "speakersFound", "reused", "reason"):
        separation.pop(key, None)
    for key in (
        "wallDurationMs",
        "resumed",
        "speechSegments",
        "sourceSpansSeparated",
        "recognitionFallback",
        "recognitionProfile",
        "transcriptStyle",
        "transcriptId",
        "offsetsAssumedZero",
        "silentTracks",
    ):
        writing.pop(key, None)
    details["writingDown"] = dict(
        writing, **dict(facts, speakerSeparation=dict(separation, **facts["speakerSeparation"]))
    )
    return details


def offsets_assumed_zero(tracks):
    """D55 (M9): this attempt placed a track whose start offset is unknown at 0.

    A D56 silent track is never placed: it is neither recognised nor rejoined.
    """
    return any(track.get("offsetMs") is None for track in tracks if not track.get("silent"))


def silent_tracks(tracks):
    """D56 (R75 Q1): session.json ids of the tracks this attempt left out, in track order.

    The id is the track entry's own (`captureTrackId`, as in captureRecord and
    `x["codemyriad.io"].tracks[]`), so each span of a source is listed on its own.
    """
    ids = (track.get("captureTrackId", track["id"]) for track in tracks if track.get("silent") is True)
    return list(dict.fromkeys(i for i in ids if isinstance(i, str) and 0 < len(i) <= 200))[:1001]


def recognition_fallback(value):
    """D52.4 (R71, D63 #1): this attempt's G10 decisions, validated child output, or None."""
    if not isinstance(value, dict) or value.get("method") != "vadFreeWindows":
        return None
    windows = {key: value.get(key) for key in ("windowMs", "overlapMs")}
    if any(type(v) is not int or not 0 < v <= 600000 for v in windows.values()):
        return None
    tracks = []
    for entry in value.get("tracks", [])[:64] if isinstance(value.get("tracks"), list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("trackId"), str) or not entry["trackId"]:
            continue
        counts = [entry.get(key) for key in ("vadWords", "fallbackWords")]
        # D63 #1: the track's own active seconds and its speaker's, pooled over its tracks.
        seconds = [entry.get(key) for key in ("activeSeconds", "personActiveSeconds")]
        if (
            any(type(c) is not int or not 0 <= c <= 9007199254740991 for c in counts)
            or any(type(s) not in (int, float) or not 0 <= s <= 86400 for s in seconds)
            or seconds[0] > seconds[1]
            or type(entry.get("used")) is not bool
        ):
            continue
        tracks.append(
            dict(
                trackId=entry["trackId"][:200],
                vadWords=counts[0],
                fallbackWords=counts[1],
                activeSeconds=seconds[0],
                personActiveSeconds=seconds[1],
                used=entry["used"],
            )
        )
    return dict(method="vadFreeWindows", **windows, tracks=tracks) if tracks else None


def separation_unavailable(models, tracks, origin):
    from .diarization import group_tracks

    if not any(group["eligible"] for group in group_tracks(tracks, origin=origin)):
        reason = "notApplicable"
    elif models is None:
        reason = "unavailable"
    else:
        state = models.snapshot() if hasattr(models, "snapshot") else {}
        reason = "modelsNotInstalled" if state.get("downloaded") is False else "modelNotReady"
    return dict(status="skipped", reason=reason)


def separation_result(result, groups, reused):
    from .diarization import usable
    from .nemotron_model import MODEL_ID, MODEL_TAG, REVISION

    if not isinstance(result, dict) or result.get("model") != MODEL_TAG:
        return dict(status="failed", reason="processingFailed")
    # D56 (R75 Q2): groups the worker skipped for disk space carry reason lowDisk.
    diagnostics = result.get("diagnostics") if isinstance(result.get("diagnostics"), list) else []
    low_disk = bool(diagnostics) and all(isinstance(d, dict) and d.get("reason") == "lowDisk" for d in diagnostics)
    # Groups too short to separate do not hide that the others had no room.
    if low_disk and all(group["durationMs"] < 200 for group in groups):
        return dict(status="skipped", reason="lowDisk")
    if not groups:
        return dict(status="failed", reason="processingFailed")
    if all(group["durationMs"] < 200 for group in groups):
        return dict(status="skipped", reason="tooShort", modelId=MODEL_ID, modelRevision=REVISION)
    voices = {(group["id"], turn["speaker"]) for group in groups for turn in group["turns"] if usable(turn)}
    if len(voices) > 1000:
        return dict(status="failed", reason="processingFailed")
    partial = bool(result.get("diagnostics"))
    facts = dict(
        status="partial" if partial else "completed",
        modelId=MODEL_ID,
        modelRevision=REVISION,
        speakersFound=len(voices),
        reused=all(group["id"] in reused for group in groups),
    )
    if partial:
        facts["reason"] = "lowDisk" if low_disk else "processingFailed"
    return facts
