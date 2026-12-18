# SPDX-License-Identifier: GPL-3.0-or-later
"""One FIFO per app, at most one speech child; no engine import in GTK."""

import contextlib
import importlib.util
import logging
import math
import os
import platform
import sys
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

from . import cohere_model, recognition_cache, voices_logic
from .library import LibraryScanner, library_root, meeting_id, track_identity, track_rows
from .library_edits import mutation, transaction
from .live_transcript import LiveSegment, LiveTranscripts, segment_text
from .meeting_store import atomic_json, read_metadata, saved_transcript, transcript_snapshot, update_metadata
from .storage_compat import META
from .strings import text
from .transcript_publish import TranscriptPublisher
from .whistle_client import WhistleClient
from .whistle_worker import onnxruntime_dir

LOG = logging.getLogger(__name__)
REFERENCE = dict(kind="sidecar", file="transcript.json", format="cassini.words.v1")
RECOGNITION_CACHE_FILE = recognition_cache.FILE


def frozen_style(transcript, preference, *, paused=False):
    """Keep live/paused work and migrate only unfinished implicit Verbatim jobs."""
    status = transcript.get("status")
    if status in ("queued", "running", "none") and transcript.get("jobStyle") in ("clean", "verbatim"):
        return transcript["jobStyle"]
    model = transcript.get("model")
    if status in ("queued", "running") and "queuedModel" not in transcript and model in (None, cohere_model.MODEL_TAG):
        return "verbatim"
    if status == "none" and paused and model == cohere_model.MODEL_TAG:
        return "verbatim"
    return preference


class TranscriptionMode(StrEnum):
    """D-1117/D111 non-UI policy: when a stopped recording is written down.

    `transcribeWhileRecording` is the shipped default (D111): it precomputes raw
    segment recognition while recording and hands off warm to Stop finalization
    (D-1121). `afterStop` waits until Stop before starting recognition.
    `recordOnly` saves audio only and waits for the user's Transcribe.
    `recordOnly` and `afterStop` never start a worker while recording; capture
    never sees this value.
    """

    RECORD_ONLY = "recordOnly"
    AFTER_STOP = "afterStop"
    TRANSCRIBE_WHILE_RECORDING = "transcribeWhileRecording"

    @classmethod
    def parse(cls, value):
        """A mode from its member, contract value, or snake/UPPER_SNAKE name; anything else raises."""
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            for mode in cls:
                if value in (mode.value, mode.name.lower(), mode.name):
                    return mode
        raise ValueError(f"Unknown transcription mode: {value!r}")


def recognition_cache_model(selected, bundle):
    """The cache header identity: the verified checkpoint plus runtime, or bundle; never just a name."""
    from .parakeet_model import MODEL_ID, MODEL_TAG
    from .transcribe_runtime import runtime_identity as transcribe_runtime_identity

    if selected == MODEL_ID:
        return recognition_cache.parakeet_identity(MODEL_TAG, Path(__file__).with_name("sherpa-pins.json"))
    if selected == cohere_model.MODEL_ID:
        return recognition_cache.cohere_identity(cohere_model.MODEL_TAG, transcribe_runtime_identity())
    return recognition_cache.whistle_identity(bundle)


def _worker_reported_identity(client) -> str | None:
    """The modelIdentity reported in the worker's `ready` handshake, when valid."""
    ready = getattr(client, "ready", None)
    if isinstance(ready, dict):
        reported = ready.get("modelIdentity")
        if recognition_cache.is_valid_model_identity(reported):
            return reported
    return None


def resolve_transcription_mode(app) -> TranscriptionMode:
    """Resolve the active TranscriptionMode from an explicit app attribute or ZIRMETO_TRANSCRIPTION_MODE.

    Explicit per-instance `app.transcription_mode` is validated strictly (raising on
    unknown values). When not overridden on the instance, `ZIRMETO_TRANSCRIPTION_MODE`
    is consulted and unknown env values fall back to `transcribeWhileRecording` with a warning.
    """
    instance_dict = getattr(app, "__dict__", None)
    if isinstance(instance_dict, dict) and "transcription_mode" in instance_dict:
        explicit = instance_dict["transcription_mode"]
        if explicit is not None:
            return TranscriptionMode.parse(explicit)
    env_raw = os.environ.get("ZIRMETO_TRANSCRIPTION_MODE")
    if env_raw:
        try:
            return TranscriptionMode.parse(env_raw)
        except ValueError:
            LOG.warning("Ignoring unknown ZIRMETO_TRANSCRIPTION_MODE=%r; using transcribeWhileRecording", env_raw)
            return TranscriptionMode.TRANSCRIBE_WHILE_RECORDING
    default = getattr(app, "transcription_mode", TranscriptionMode.TRANSCRIBE_WHILE_RECORDING)
    return TranscriptionMode.parse(TranscriptionMode.TRANSCRIBE_WHILE_RECORDING if default is None else default)


def auto_write_enabled(app):
    """Whether a stopped capture is written down without the user's Transcribe.

    Every capture-stop and close path asks this; `recordOnly` keeps audio only.
    Resuming an already queued or running job is gated on `transcription_enabled` alone.
    """
    if not getattr(app, "transcription_enabled", False):
        return False
    return resolve_transcription_mode(app) is not TranscriptionMode.RECORD_ONLY


def bundle_path():
    return Path(os.environ.get("ZIRMETO_WHISTLE_BUNDLE", Path(__file__).resolve().parent.parent / "whistle"))


def unavailable_reason(bundle=None):
    """Why this computer cannot write meetings down, or None when it can.

    Cheap and import-free: GTK must never import NumPy, ONNX Runtime or the
    engine, so dependencies are only located, not loaded: NumPy in this
    Python, ONNX Runtime in the app's private directory (packages) or else in
    this Python. The worker still verifies every bundle hash, and every file
    of the private ONNX Runtime, before it loads anything.
    """
    if sys.platform != "linux" or platform.machine() != "x86_64":
        return f"the offline engine runs only on Linux x86_64, not {sys.platform} {platform.machine()}"
    libc = platform.libc_ver()[0]
    if libc != "glibc":
        return f"the offline engine needs glibc, not {libc or 'this C library'}"
    bundle = Path(bundle) if bundle else bundle_path()
    if not (bundle / "pins.json").is_file():
        return f"the offline engine is not installed (no {bundle / 'pins.json'})"
    missing = ["numpy"] if importlib.util.find_spec("numpy") is None else []
    if onnxruntime_dir() is None and importlib.util.find_spec("onnxruntime") is None:
        missing.append("onnxruntime")
    if missing:
        return "Python cannot find " + " and ".join(missing)
    return None


def matched_live_names(prints, voices):
    """Only automatic matches can label live lines. Compare rivals on one continuous input."""
    by_id = {voice.get("id"): voice for voice in voices if isinstance(voice, dict)}
    assigned = {}
    for key, found in voices_logic.match(prints, voices).items():
        voice = by_id.get(found["voiceId"])
        if found["state"] == "auto" and voice is not None and isinstance(voice.get("name"), str):
            assigned[key] = (voice["name"], voice["id"])
    return assigned


def track_speaker(track):
    """Speaker id, name and provenance of one capture track.

    D-1220: a browser participant track (Nextcloud Talk) carries the name the
    call showed for it; that names its speaker, with provenance `source` (the
    name came from the capture source, as Me's and The others' do).
    """
    if track["kind"] in ("microphone", "local"):
        return "me", text("common.me"), "source"
    if track["kind"] != "system":
        if track.get("name"):
            return "track-" + track["id"], track["name"], "source"
        return "track-" + track["id"], None, "unnamed"
    return "others", text("common.theOthers"), "source"


def should_auto_write(meeting, previous, mode=TranscriptionMode.TRANSCRIBE_WHILE_RECORDING):
    if TranscriptionMode.parse(mode) is TranscriptionMode.RECORD_ONLY:
        return False  # Audio only; the user's Transcribe still enqueues it.
    if (
        previous is None
        or meeting.origin != "own"
        or meeting.lifecycle != "saved"
        or meeting.capture_state not in ("completed", "interrupted")
        or meeting.transcript != "none"
        or not meeting.metadata_editable
        or meeting.directory.parent.name == "sessions"
        and meeting.directory.parent.parent.name == META
        and meeting.published_file is None
    ):
        return False
    before = previous.get(meeting.key)
    return (
        before is None
        or before[0] in ("recording", "saving")
        or before[1] not in ("completed", "interrupted")
        or len(before) > 2
        and not before[2]
        and meeting.published_file is not None
    )


def session_presence(track):
    """D52.2 present or unknown time as merged 16 kHz [start, end) ranges from the session origin.

    The job carries only this form: the child derives its track-relative
    ranges from it and the offset (D63 #3 compares a word's midpoint here),
    so the ranges are sent once. None when the track is not placed.
    """
    from .source_ownership import presence, samples

    if track.start_offset_ms is None:
        return None

    def row(value):
        anchors = [list(point) for point in value.clock_anchors]
        return dict(
            offsetMs=value.start_offset_ms,
            sampleRate=value.sample_rate,
            frames=value.frames,
            **({"clockAnchors": anchors} if anchors else {}),
        )

    logical = dict(row(track), gaps=track.gaps)
    if track.spans:
        logical["spans"] = [row(span) for span in track.spans]
    found = presence(logical, track.ownership_windows)
    if found is None:
        return None
    merged = []
    for start, end in sorted(samples((*found.present, *found.unknown))):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def prepare_tracks(meeting, *, diagnostics=None, silent=None):
    """One job per readable track. `silent(track)` marks D56 silent tracks.

    A silent track, including one with no samples at all, keeps its job, its
    speaker row and its place in the D11 layout, flagged `silent`. It is never
    recognised, rejoined or given an overlap lane, so it cannot push a live span
    of its source onto a lane; its speaker ID stays reserved, so no lane takes it.
    A track session.json lists but this reader cannot read keeps its place in
    the lanes, as session.json states it, so a missing file moves no lane; one
    the file's x tracks list keeps its id reserved (library.track_rows and
    source_ownership.speaker_lanes, shared with the gap map).
    """
    # Identity/kind come only from the scanner's validated or recovered model.
    tracks = []
    speakers = {}
    for index, track in enumerate(meeting.tracks):
        identity = track.source_track_id or track_identity(track)
        participant_name = getattr(track, "participant_name", None)
        speaker, name, provenance = track_speaker(dict(id=identity, kind=track.kind, name=participant_name))
        if len(speaker) > 256:
            raise ValueError("Capture speaker identifier exceeds metadata limit")
        tracks.append(
            dict(
                id=track.path.name,
                **(
                    {"participantName": participant_name}
                    if isinstance(participant_name, str) and participant_name
                    else {}
                ),
                **({"labelSource": "dom"} if getattr(track, "dom_label", False) else {}),
                **({"captureTrackId": track.id} if track.id is not None else {}),
                path=str(track.path),
                offsetMs=track.start_offset_ms,
                speaker=speaker,
                kind=track.kind,
                frames=track.frames,
                sampleRate=track.sample_rate,
                # S-12 §5: the child dispatches the decoder by codec; WAV jobs are unchanged.
                **({"codec": "opus"} if track.codec == "opus" else {}),
                **(
                    dict(
                        clockAnchors=[list(point) for point in track.clock_anchors],
                        channels=track.channels,
                        sessionDirectory=str(meeting.directory),
                    )
                    if track.clock_anchors or track.codec == "opus"
                    else {}
                ),
            )
        )
        speakers.setdefault(speaker, dict(id=speaker, name=name, provenance=provenance, colourIndex=index))
        if name is not None and speakers[speaker]["name"] is None:
            # A later span of the same source may be the one that carries its call name.
            speakers[speaker].update(name=name, provenance=provenance)
        # D56: no samples is fewer than 32 non-zero frames; nothing reads such a file.
        if not track.frames or silent is not None and silent(track):
            tracks[-1]["silent"] = True
        if not track.frames:
            continue
        owned = [span.ownership_windows for span in track.spans if span.ownership_windows is not None]
        if track.ownership_windows is not None:
            tracks[-1]["ownershipWindows"] = [list(window) for window in track.ownership_windows]
        elif owned:
            from dataclasses import replace

            from .source_ownership import union

            # D19: an unplaced span sounds unclipped from its assumed zero; its placed siblings
            # are masked by their own windows (below) and here, after the 16 kHz FIR. The
            # display end is floored to whole ms, so one more ms covers its last samples.
            assumed = [
                (0, replace(span, start_offset_ms=0).display_end_ms + 1)
                for span in track.spans
                if span.start_offset_ms is None
            ]
            tracks[-1]["ownershipWindows"] = [list(window) for window in union(owned[0], assumed)]
        # D52.2: the G10 fallback measures and windows only present or unknown time;
        # D63 #3: the child writes only words whose midpoint lies in it.
        if (present := session_presence(track)) is not None:
            tracks[-1]["sessionPresence"] = present
        if track.spans:
            tracks[-1]["spans"] = [
                dict(
                    file=span.path.relative_to(meeting.directory).as_posix(),
                    frames=span.frames,
                    sampleRate=span.sample_rate,
                    channels=span.channels,
                    startOffsetMs=span.start_offset_ms,
                    **({"clockAnchors": [list(point) for point in span.clock_anchors]} if span.clock_anchors else {}),
                    **({"codec": "opus", "decodedRate": 48000} if span.codec == "opus" else {}),
                    **(
                        {"ownershipWindows": [list(window) for window in span.ownership_windows]}
                        if span.ownership_windows is not None and track.ownership_windows is None
                        else {}
                    ),
                )
                for span in track.spans
            ]
            tracks[-1]["sessionDirectory"] = str(meeting.directory)
    from .source_ownership import speaker_lanes

    # R64 lanes from every track the session or file lists, as the gap map reads them.
    rows, _stored_silent = track_rows(
        meeting.tracks, getattr(meeting, "extensions", None), getattr(meeting, "lane_rows", ())
    )
    left_out = {
        track_identity(scanned) for scanned, job in zip(meeting.tracks, tracks, strict=True) if job.get("silent")
    }
    lanes, separation_diagnostics = speaker_lanes(rows, silent=left_out, strict=True)
    if diagnostics is not None:
        diagnostics.extend(separation_diagnostics)
    lanes = {row.get("id"): lane for row, lane in zip(rows, lanes, strict=True) if lane is not None}
    for scanned, track in zip(meeting.tracks, tracks, strict=True):
        lane = lanes.get(track_identity(scanned))
        if lane is not None and lane != track["speaker"]:
            speakers.setdefault(
                lane,
                dict(
                    speakers[track["speaker"]],
                    id=lane,
                    colourIndex=max(s["colourIndex"] for s in speakers.values()) + 1,
                ),
            )
            track["baseSpeaker"] = track["speaker"]
            track["speaker"] = lane
    for diagnostic in separation_diagnostics:
        LOG.warning("Transcription diagnostic: %s", diagnostic)
    return tracks, speakers


def reserved_speakers(meeting, jobs=()):
    """D64: every speaker id the meeting's listed tracks hold, readable, unreadable or missing.

    Each row's base id and its R64 lane, from the rows the write-down and the
    gap map read (library.track_rows, source_ownership.speaker_lanes), and the
    jobs' own speakers. `jobs` are prepare_tracks' (one per scanned track); their
    D56 silent tracks take no lane, as there.
    """
    from .source_ownership import speaker_lanes, track_speaker_id

    rows, _stored_silent = track_rows(
        meeting.tracks, getattr(meeting, "extensions", None), getattr(meeting, "lane_rows", ())
    )
    left_out = (
        {track_identity(scanned) for scanned, job in zip(meeting.tracks, jobs, strict=True) if job.get("silent")}
        if jobs
        else set()
    )
    lanes, _diagnostics = speaker_lanes(rows, silent=left_out)
    bases = [track_speaker_id(row) for row in rows]
    return {identifier for identifier in bases + lanes if identifier is not None} | {job["speaker"] for job in jobs}


def recorded_silent_tracks(metadata):
    """D56: the ids meeting.json lists in writingDown.silentTracks; absent means none."""
    details = metadata.get("recordingDetails")
    writing = details.get("writingDown") if isinstance(details, dict) else None
    listed = writing.get("silentTracks") if isinstance(writing, dict) else None
    return frozenset(i for i in listed if isinstance(i, str)) if isinstance(listed, list) else frozenset()


def may_recognise(identifier, previous):
    """Whether a saved-voice match may name this meeting.json speaker entry.

    Never over a name the person typed or cleared, a background voice, or
    (D-1220) the name the call itself showed for a participant's track.
    """
    return (
        previous.get("provenance") != "user"
        and not (previous.get("provenance") == "source" and identifier not in ("me", "others"))
        and not previous.get("nameCleared")
        and not previous.get("background")
    )


def voice_group(identifier):
    """The D11 group of a D24 `<group>~n` voice id, or None for any other id."""
    group, separator, ordinal = identifier.rpartition("~")
    return group if separator and group and ordinal.isdigit() else None


def unassigned_voice(identifier, colour_index, source):
    return dict(id=identifier, name=None, provenance="unnamed", colourIndex=colour_index, voiceSource=dict(source))


def _retained_snapshot(directory):
    try:
        snapshot = transcript_snapshot(directory)
    except (OSError, ValueError):
        return None
    return snapshot if snapshot is not None and len(snapshot["items"]) > 0 else None


def _retained_count(directory):
    """How many words the working snapshot holds, which a new attempt keeps until it catches up.

    D67.2: a failed attempt leaves its partial transcript.json for Try again. The
    retained count is that sidecar's, read through the validated reader, never the
    words a reader shows: a published meeting shows its file's words (D47), which
    a failure leaves as they were, so they would let a shorter retry overwrite the
    longer snapshot. A missing or unreadable sidecar retains nothing.
    """
    snapshot = _retained_snapshot(directory)
    return len(snapshot["items"]) if snapshot is not None else 0


def _discard_recognition_cache(directory):
    with contextlib.suppress(OSError):
        (directory / RECOGNITION_CACHE_FILE).unlink(missing_ok=True)
    recognition_cache.remove_journal(directory)


def update_progress_metadata(
    directory,
    speakers,
    *,
    check_active=None,
    transient=False,
    transcript_body=None,
    voice_sources=None,
    reserved=(),
    recognised_names=None,
    **changes,
):
    """Write planned speakers; G12 keeps a voice's name only while its source matches.

    A planned `<group>~n` entry carries `voiceSource`. A previous entry for the
    same id keeps its name only when its stamp is equal; otherwise it becomes
    unassigned, as does any other `<group>~*` entry of a re-diarized group whose
    stamp differs. `voice_sources` adds groups that produced no voice this run.
    D64: a planned track or lane row never inherits an old voice row of its id,
    and a `reserved` id (a listed track's, readable or not) is never one of a
    group's voices, so its row is left as it is.
    """
    with mutation(directory):
        if check_active is not None:
            check_active()
        current = read_metadata(directory)
        if transient and current["transcript"].get("replacingDefault") is True:
            # Partial words already project their speakers in the reader. Keep
            # the saved roster and any live edits until the replacement commits.
            if all(current.get(key) == value for key, value in changes.items()):
                return False
            update_metadata(directory, before_commit=check_active, transient=True, **changes)
            return True
        existing = {speaker["id"]: speaker for speaker in current["speakers"]}
        merged = dict(existing)
        sources = dict(voice_sources or {})
        for identifier, planned in speakers.items():
            if "voiceSource" in planned and (group := voice_group(identifier)) is not None:
                sources.setdefault(group, planned["voiceSource"])
        reset = {}
        for identifier, planned in speakers.items():
            previous = existing.get(identifier, {})
            if "voiceSource" in planned and previous and previous.get("voiceSource") != planned["voiceSource"]:
                merged[identifier] = unassigned_voice(identifier, planned["colourIndex"], planned["voiceSource"])
                reset[identifier] = previous
                continue
            if "voiceSource" in previous and "voiceSource" not in planned:
                # D64: the id was a voice and is now a track or lane speaker; it keeps nothing of the voice.
                merged[identifier] = dict(planned)
                reset[identifier] = previous
                continue
            merged[identifier] = dict(previous, **planned)
            if previous.get("provenance") in ("user", "recognised", "unnamed") and not (
                # D-1220: a call name fills a speaker nobody named or cleared (a
                # recording transcribed before names were read gets them on Transcribe again).
                identifier not in ("me", "others")
                and planned.get("provenance") == "source"
                and planned.get("name") is not None
                and previous.get("provenance") == "unnamed"
                and previous.get("name") is None
                and not previous.get("nameCleared")
            ):
                merged[identifier] = previous
        for identifier, previous in existing.items():
            group = voice_group(identifier)
            if (
                identifier in speakers
                or identifier in reserved
                or group not in sources
                or previous.get("voiceSource") == sources[group]
            ):
                continue
            merged[identifier] = unassigned_voice(identifier, previous.get("colourIndex", 0), sources[group])
            reset[identifier] = previous
        # A replacement defers recognised names too. Recheck against the
        # latest roster, including any names the person just typed or cleared.
        for identifier, name in (recognised_names or {}).items():
            if identifier in speakers and may_recognise(identifier, merged[identifier]):
                merged[identifier] = dict(merged[identifier], name=name, provenance="recognised")
        changes["speakers"] = list(merged.values())
        history = current.get("speakerMerges")
        if reset and isinstance(history, list):
            kept = [
                entry
                for entry in history
                if not isinstance(entry, dict)
                or not any(isinstance(end, str) and end in reset for end in (entry.get("from"), entry.get("into")))
            ]
            if kept != history:
                changes["speakerMerges"] = kept
        if transcript_body is None and all(current.get(key) == value for key, value in changes.items()):
            return False
        update_metadata(
            directory, before_commit=check_active, transient=transient, transcript_body=transcript_body, **changes
        )
        for identifier, previous in reset.items():
            # No file field: the dropped name is only diagnosed (D51).
            LOG.warning(
                "voiceNameReset id=%s old=%s named=%s",
                identifier,
                previous.get("provenance", "unknown"),
                previous.get("name") is not None,
            )
        return True


@dataclass(frozen=True)
class TranscriptionProgress:
    step: str = "reading"
    fraction: float = 0.0
    audio_done_ms: int = 0
    words_so_far: int = 0
    eta_minutes: int | None = None
    # D121 (D-1411): the job started from kept words or a warm recognition cache.
    resuming: bool = False
    # D121: None until the job knows whether a Speakers & matching stage runs.
    has_speaker_stage: bool | None = None
    # D121: speaker-stage audio checked of its total, while Speakers & matching runs.
    speakers_done_ms: int = 0
    speakers_total_ms: int = 0


def retained_coverage(words, tracks):
    """D121 (D-1411): 16 kHz samples per track that kept words already cover.

    `tracks` are prepare_tracks jobs. A track counts up to the end of the last
    kept word its speaker said, measured from the track's offset and capped at
    its own audible samples, so a resumed job starts its Audio done from what was
    kept instead of 0:00. One pass over the words (BUG-CLASSES #1).
    """
    last_end: dict[str, int] = {}
    for word in words:
        speaker, end_ms = getattr(word, "speaker", None), getattr(word, "end_ms", 0)
        if isinstance(speaker, str) and type(end_ms) is int and end_ms > last_end.get(speaker, 0):
            last_end[speaker] = end_ms
    covered = {}
    for track in tracks:
        if track.get("silent") is True:
            continue
        samples = max(0, int((track.get("frames") or 0) * 16000 // max(1, int(track.get("sampleRate") or 16000))))
        end_ms = last_end.get(track.get("speaker"), 0)
        relative_ms = max(0, end_ms - int(track.get("offsetMs") or 0))
        covered[track["id"]] = min(samples, relative_ms * 16) if samples > 0 else 0
    return covered


_STEP_RANK: dict[str, int] = {
    "reading": 0,
    "preparing": 1,
    "words": 2,
    "speakers": 3,
    "saving": 4,
}
_KEEP_ETA = object()


class TranscriptionQueue:
    def __init__(
        self,
        changed,
        finished,
        *,
        bundle=None,
        client_factory=WhistleClient,
        root=None,
        models=None,
        diarization_models=None,
        voice_models=None,
        voice_store=None,
        clock=time.monotonic,
        recordings=tuple,
        completed=lambda _model: None,
        transcribed=lambda _directory: None,
        progress_changed=lambda _directory: None,
        style_preference=lambda: "clean",
        mode=TranscriptionMode.TRANSCRIBE_WHILE_RECORDING,
        follow_stop_timeout=3.0,
        follow_poll_interval_ms=50,
        resource_gate=None,
        live_changed=lambda _directory: None,
    ):
        self.changed, self.finished = changed, finished
        # D-1283: None runs the follower whenever it may (tests, tools); the app passes a
        # live_resources.LiveTranscriptionGate so it waits for, and pauses without, free room.
        self.resource_gate = resource_gate
        # Called on the follower thread when a recording's live transcript grows.
        self.live_changed = live_changed
        self.live = LiveTranscripts()
        self.completed = completed
        self.transcribed = transcribed
        self.progress_changed = progress_changed
        # Folders of captures running now. G14 keeps the recorder's reserve
        # free on their volume when the job starts.
        self.recordings = recordings
        self.clock = clock
        self.bundle = Path(bundle) if bundle else bundle_path()
        self._explicit_root = root is not None
        self._root = Path(root).absolute() if root is not None else None
        self.client_factory = client_factory
        self.client = None
        self.models = models
        self.diarization_models = diarization_models
        self.voice_models, self.voice_store = voice_models, voice_store
        self.client_model = None
        self.preparer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-queue-meta")
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-transcr")
        self._stopper = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ct-tr-stop")
        self.style_preference = style_preference
        self._queued_styles = {}
        self.pending = set()
        self._resume_pending = set()
        self._voice_reruns = {}
        self.voice_pending = set()
        self._background_voices = {}
        self.lock = threading.RLock()
        self._idle = threading.Condition(self.lock)
        self._cancelled_meetings = set()
        self._stopping_meetings = set()
        self._progress: dict[Path, TranscriptionProgress] = {}
        self._context = threading.local()
        self._active_directory = None
        self._prepare_futures, self._job_futures, self._voice_futures = {}, {}, {}
        self._job_aliases: dict[Path, frozenset[Path]] = {}
        self.closed = False
        self._mode = TranscriptionMode.parse(mode)
        self._follow_stop_timeout = float(follow_stop_timeout)
        self._follow_poll_interval_ms = int(follow_poll_interval_ms)
        self._follow_generation = 0
        self._follow_directory: Path | None = None
        self._follow_aliases: frozenset[Path] = frozenset()
        self._follow_thread: threading.Thread | None = None
        self._follow_stop_event: threading.Event | None = None
        self._follow_drain_requested = False
        self._follow_client = None
        self._follow_client_model: str | None = None
        self._follow_diarization_ready: bool | None = None
        self._follow_drained = threading.Event()
        self._warm_client = None
        self._warm_client_model: str | None = None
        self._warm_diarization_ready: bool | None = None
        self._warm_directory: Path | None = None
        self._warm_aliases: frozenset[Path] = frozenset()

    @property
    def root(self) -> Path:
        if self._root is None:
            return library_root(None).absolute()
        return self._root

    @property
    def mode(self) -> TranscriptionMode:
        with self.lock:
            return self._mode

    def _canonical_follow_dir(self, directory) -> Path:
        path = Path(directory)
        try:
            return path.resolve()
        except (OSError, RuntimeError):
            return path.absolute()

    def _follow_still_valid(self, directory: Path, stop_event: threading.Event, generation: int) -> bool:
        with self.lock:
            return (
                not self.closed
                and self._mode is TranscriptionMode.TRANSCRIBE_WHILE_RECORDING
                and self._follow_generation == generation
                and self._follow_directory == directory
                and not stop_event.is_set()
                and not self._any_alias_in(self._follow_aliases, self._cancelled_meetings)
                and not self._any_alias_in(self._follow_aliases, self._stopping_meetings)
                and not self.pending
                and not self.voice_pending
                and self._active_directory is None
            )

    @staticmethod
    def _client_can_follow(candidate) -> bool:
        return (
            candidate is not None
            and getattr(candidate, "is_alive", lambda: False)()
            and all(hasattr(candidate, name) for name in ("start_follow", "poll_follow_event", "stop_follow"))
        )

    def _cohere_selected(self):
        # The offline single-engine adapters have no selection UI or snapshot.
        return hasattr(self.models, "start_cohere") and self.models.snapshot()["selected"] == cohere_model.MODEL_ID

    def _startup_options(self, stopped):
        # Offline single-engine adapters have no model store or installation waits.
        make_event = getattr(self.models, "startup_cancellation", None)
        return {"cancelled": make_event(stopped)} if make_event else {}

    def _optional_starters(self, selected):
        """Only try a replacement choice if the original weights became unavailable."""
        from .parakeet_model import MODEL_ID

        if selected not in (MODEL_ID, cohere_model.MODEL_ID):
            return
        other = cohere_model.MODEL_ID if selected == MODEL_ID else MODEL_ID
        for model in (selected, other):
            if model != selected and self.models.choice_for_job() != model:
                return
            yield model, self.models.start_parakeet if model == MODEL_ID else self.models.start_cohere

    def follow_recording(self, directory) -> bool:
        """Start or attach the read-only session follower in transcribe_while_recording mode."""
        target = Path(directory).absolute()
        with self.lock:
            if (
                self.closed
                or self._mode is not TranscriptionMode.TRANSCRIBE_WHILE_RECORDING
                or self.pending
                or self.voice_pending
                or self._active_directory is not None
                or target in self._cancelled_meetings
                or target in self._stopping_meetings
            ):
                return False
            if (
                self._matches_aliases(self._follow_aliases, target)
                and self._follow_thread is not None
                and self._follow_thread.is_alive()
            ):
                return True
            stale_warm = None
            if self._matches_aliases(self._warm_aliases, target) and self._warm_client is not None:
                if getattr(self._warm_client, "is_alive", lambda: False)():
                    return True
                stale_warm = self._discard_warm_client_locked()
            previous_thread = None
            if self._follow_thread is not None and self._follow_thread.is_alive():
                previous_thread = self._signal_follower_stop_locked(drain=False, cancel_client=True)
            self._follow_generation += 1
            generation = self._follow_generation
            stop_event = threading.Event()
            self._follow_directory = target
            self._follow_aliases = frozenset((target,))
            self._follow_stop_event = stop_event
            self._follow_drain_requested = False
            self._follow_drained = threading.Event()
            thread = threading.Thread(
                target=self._follow_worker,
                args=(target, stop_event, generation, previous_thread, stale_warm, self.style_preference()),
                name="ct-follow",
                daemon=True,
            )
            self._follow_thread = thread
            thread.start()
            return True

    @staticmethod
    def _matches_aliases(aliases: frozenset[Path], directory) -> bool:
        """Pure in-memory path check (never calls Path.resolve() under lock or on GTK)."""
        return bool(aliases) and Path(directory).absolute() in aliases

    @staticmethod
    def _any_alias_in(aliases: frozenset[Path], members) -> bool:
        return bool(aliases) and any(alias in members for alias in aliases)

    @staticmethod
    def _identity_matches_expected(client, expected: str | None) -> bool:
        reported = _worker_reported_identity(client)
        return not (reported is not None and expected is not None and reported != expected)

    def sync_recordings(self, directories, *, saving=()) -> None:
        """Observe live recording and actively-saving directories; never spawns outside speed mode.

        Picks one stable follower target per refresh (live recording first, then saving
        session). When both are empty, releases any active follower or warm worker whose
        session is not already queued/active for post-Stop transcription. Purely in-memory
        under `self.lock` (no Path.resolve() on GTK).
        """
        warm = None
        target_to_follow = None
        with self.lock:
            if self._mode is not TranscriptionMode.TRANSCRIBE_WHILE_RECORDING:
                return
            live = [Path(d).absolute() for d in directories]
            saving_paths = [Path(d).absolute() for d in saving]
            candidates = live if live else saving_paths
            if not candidates:
                # When any transcription job is queued or active, defer follower/warm cleanup
                # to the worker thread (_mark_queued_locked / _run) so an unresolved symlink
                # alias in `self.pending` never prematurely cancels a matching warm worker.
                if not self.pending and self._active_directory is None:
                    if self._follow_directory is not None:
                        self._signal_follower_stop_locked(drain=False, cancel_client=True)
                    if self._warm_directory is not None:
                        warm = self._discard_warm_client_locked()
            else:
                if (
                    self._follow_directory is not None
                    and any(self._matches_aliases(self._follow_aliases, d) for d in candidates)
                    and self._follow_thread is not None
                    and self._follow_thread.is_alive()
                ):
                    return
                target_to_follow = candidates[0]
        if warm is not None:
            self._close_client_async(warm)
        if target_to_follow is not None:
            self.follow_recording(target_to_follow)

    def notify_session_finished(self, directory) -> bool:
        """Overlap read-only tail planning/ASR with Opus publication in speed mode."""
        return self.follow_recording(directory)

    def _close_client_async(self, client) -> None:
        """Signal a detached client immediately and reap it off the caller (GTK) thread."""
        if client is None:
            return
        if hasattr(client, "cancel"):
            with contextlib.suppress(Exception):
                client.cancel()

        def reap():
            with contextlib.suppress(Exception):
                client.close()

        threading.Thread(target=reap, daemon=True, name="ct-reap").start()

    def release_failed_publication(self, directory) -> None:
        """Release any tail follower or warm worker held for a session whose publication failed or was discarded."""
        with self.lock:
            if self._matches_aliases(self._follow_aliases, directory):
                self._signal_follower_stop_locked(drain=False, cancel_client=True)
            warm = self._discard_warm_client_locked() if self._matches_aliases(self._warm_aliases, directory) else None
        self.live.clear(directory)
        self.live_changed(directory)
        if warm is not None:
            self._close_client_async(warm)

    def _discard_warm_client_locked(self):
        warm = self._warm_client
        self._warm_client = None
        self._warm_client_model = None
        self._warm_diarization_ready = None
        self._warm_directory = None
        self._warm_aliases = frozenset()
        return warm

    def _signal_follower_stop_locked(self, *, drain: bool, cancel_client: bool = False):
        if self._follow_stop_event is not None:
            if drain:
                self._follow_drain_requested = True
            else:
                self._follow_drain_requested = False
            self._follow_stop_event.set()
        client = self._follow_client
        if cancel_client and client is not None and hasattr(client, "cancel"):
            client.cancel()
        return self._follow_thread

    def preempt_follower(self, *, drain: bool = False, wait: bool = False) -> None:
        """Stop any active recording-time follower and discard mismatched warm workers."""
        with self.lock:
            thread = self._signal_follower_stop_locked(drain=drain, cancel_client=not drain)
            warm = self._discard_warm_client_locked() if not drain else None
        if warm is not None:
            if wait:
                if hasattr(warm, "cancel"):
                    warm.cancel()
                with contextlib.suppress(Exception):
                    warm.close()
            else:
                self._close_client_async(warm)
        if wait and thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(1.0, self._follow_stop_timeout + 2.0))

    def model_changed(self) -> None:
        """Preempt the follower if the user switched speech or speaker models in Preferences."""
        selected = self.models.snapshot().get("selected") if self.models is not None else None
        diar_ready = None
        if self.diarization_models is not None and hasattr(self.diarization_models, "snapshot"):
            diar_snap = self.diarization_models.snapshot()
            if not diar_snap.get("busy"):
                diar_ready = bool(diar_snap.get("ready"))
        with self.lock:
            follow_mismatch = (
                selected is not None and self._follow_client_model is not None and self._follow_client_model != selected
            ) or (
                diar_ready is not None
                and self._follow_diarization_ready is not None
                and self._follow_diarization_ready != diar_ready
            )
            warm_mismatch = (
                selected is not None and self._warm_client_model is not None and self._warm_client_model != selected
            ) or (
                diar_ready is not None
                and self._warm_diarization_ready is not None
                and self._warm_diarization_ready != diar_ready
            )
        if follow_mismatch or warm_mismatch:
            self.preempt_follower(drain=False, wait=False)

    def _wait_follower_stopped(self, *, drain_for: Path | frozenset[Path] | None = None) -> None:
        """Wait off-GTK for the follower thread to hand off or terminate before _run()."""
        if isinstance(drain_for, frozenset):
            drain_aliases = drain_for
        elif drain_for is not None:
            drain_aliases = frozenset((Path(drain_for).absolute(), self._canonical_follow_dir(drain_for)))
        else:
            drain_aliases = frozenset()
        with self.lock:
            same = bool(drain_aliases) and self._any_alias_in(drain_aliases, self._follow_aliases)
            thread = self._signal_follower_stop_locked(drain=same, cancel_client=not same)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(1.0, self._follow_stop_timeout + 5.0))
            if thread.is_alive():
                with self.lock:
                    client = self._follow_client
                if client is not None and hasattr(client, "cancel"):
                    client.cancel()
                thread.join(timeout=2.0)

    def _claim_warm_client(self, selected: str, directory: Path):
        expected_identity = recognition_cache_model(selected, self.bundle)
        with self.lock:
            warm = self._warm_client
            warm_model = self._warm_client_model
            self._warm_client = None
            self._warm_client_model = None
            self._warm_diarization_ready = None
            self._warm_directory = None
            self._warm_aliases = frozenset()
        if warm is None:
            return None
        if (
            warm_model == selected
            and getattr(warm, "is_alive", lambda: False)()
            and self._identity_matches_expected(warm, expected_identity)
        ):
            return warm
        with contextlib.suppress(Exception):
            warm.close()
        return None

    def _follow_worker(
        self,
        directory: Path,
        stop_event: threading.Event,
        generation: int,
        previous_thread: threading.Thread | None = None,
        stale_warm=None,
        style="clean",
    ) -> None:
        client = None
        client_model = None
        cache_entries: dict[str, dict] = {}
        cache_budget = None
        cache_dirty = False
        cache_model = None
        canonical = directory
        aliases = frozenset((directory,))
        # Fresh entries waiting for their follow-segment event (D-1283 live transcript).
        fresh_entries: dict[str, dict] = {}

        def check_cache_writable():
            with self.lock:
                if self.closed or self._any_alias_in(aliases, self._cancelled_meetings):
                    raise CancelledError()

        def flush_follow_cache():
            nonlocal cache_dirty
            if not cache_dirty or not cache_model or not cache_entries:
                return
            try:
                check_cache_writable()
                if not canonical.is_dir():
                    return
                atomic_json(
                    canonical / RECOGNITION_CACHE_FILE,
                    recognition_cache.document(cache_model, cache_entries),
                    before_commit=check_cache_writable,
                )
                recognition_cache.remove_journal(canonical)
                cache_dirty = False
            except (CancelledError, OSError, ValueError):
                pass

        def handle_follow_event(event):
            nonlocal cache_dirty
            if not isinstance(event, dict):
                return
            ev_type = event.get("type")
            if ev_type == "follow-idle":
                self._follow_drained.set()
                with self.lock:
                    self._idle.notify_all()
                return
            if ev_type == "follow-segment":
                show_segment(event.get("segment"))
                return
            if ev_type == "follow-speakers":
                show_speakers(event)
                return
            if ev_type == "follow-voiceprint":
                match_live_voice(event)
                return
            if ev_type != "follow-cache":
                return
            entry = event.get("cacheEntry")
            if not cache_model or cache_budget is None or not isinstance(entry, dict):
                return
            key = entry.get("key")
            value = {name: entry.get(name) for name in ("sampleCount", "text", "language", "relativeWords")}
            if recognition_cache.valid_entry(key, value) and len(fresh_entries) < 64:
                fresh_entries[key] = value
            if not cache_budget.try_add(key, value):
                return
            cache_dirty = True
            try:
                check_cache_writable()
                if canonical.is_dir():
                    recognition_cache.append_journal_entry(canonical, cache_model, key, value)
            except (CancelledError, OSError, ValueError):
                pass
            with self.lock:
                self._idle.notify_all()

        def show_segment(segment):
            if not isinstance(segment, dict):
                return
            key, session_ms, track = segment.get("key"), segment.get("sessionMs"), segment.get("track")
            if not isinstance(key, str) or type(session_ms) is not int or session_ms < 0 or not isinstance(track, str):
                return
            entry = fresh_entries.pop(key, None) or cache_entries.get(key)
            if entry is None:
                return
            kind = segment.get("kind") if isinstance(segment.get("kind"), str) else ""
            duration = segment.get("durationMs")
            duration = duration if type(duration) is int and 0 <= duration <= 3_600_000 else 0
            name = segment.get("name") if isinstance(segment.get("name"), str) else ""
            live = LiveSegment(session_ms, track, key, kind, segment_text(entry), duration, name[:200])
            with self.lock:
                current = self._follow_generation == generation and not self.closed
            if current and self.live.add(aliases, live):
                self.live_changed(directory)

        def live_is_current():
            with self.lock:
                return self._follow_generation == generation and not self.closed

        def show_speakers(event):
            # D118 Tier 2: live Sortformer turns of the mixed track.
            track, turns = event.get("track"), event.get("turns")
            if not isinstance(track, str) or not isinstance(turns, list) or len(turns) > 4096:
                return
            sequence, start = event.get("generation", 0), event.get("fromMs", 0)
            if type(sequence) is not int or type(start) is not int or sequence < 0:
                return
            if live_is_current() and self.live.add_speaker_turns(
                aliases, track, turns, generation=(generation, sequence), start=max(0, start)
            ):
                self.live_changed(directory)

        def match_live_voice(event):
            # A second source can hear the same person. Only its own speakers are rivals.
            track, speaker, embedding = event.get("track"), event.get("speaker"), event.get("embedding")
            sequence = event.get("generation", 0)
            if (
                self.voice_store is None
                or type(sequence) is not int
                or sequence < 0
                or not isinstance(track, str)
                or type(speaker) is not int
                or not isinstance(embedding, list)
                or len(embedding) != voices_logic.DIMENSION
                or not all(type(value) in (int, float) and math.isfinite(value) for value in embedding)
            ):
                return
            if not live_is_current():
                return
            stream = (generation, sequence)
            prints = self.live.add_voice_print(aliases, track, speaker, embedding, generation=stream)
            if not prints:
                return
            voices = self.voice_store.snapshot().get("voices") or []
            assigned = matched_live_names(prints, voices)
            if live_is_current() and self.live.name_speakers(aliases, assigned, generation=stream):
                self.live_changed(directory)

        def live_speaker_options(diarization):
            # D118 Tier 2 runs only where D24 is enabled; prints only with saved voices to match.
            if diarization is None:
                return None
            voices = None
            if self.voice_models is not None and self.voice_store is not None:
                try:
                    if self.voice_store.snapshot().get("voices"):
                        voices = self.voice_models.request(canonical, origin="own")
                except (OSError, ValueError):
                    voices = None
            allowed_speakers = gate is None or bool(getattr(gate, "speakers", False))
            allowed_prints = gate is None or bool(getattr(gate, "voiceprints", False))
            return dict(
                diarize=allowed_speakers,
                voiceprints=allowed_prints and allowed_speakers and voices is not None,
                **({"voices": voices} if voices is not None else {}),
            )

        def register_follow_client(candidate):
            nonlocal client
            with self.lock:
                if not self._follow_still_valid(directory, stop_event, generation):
                    raise CancelledError()
                self._follow_client = candidate
                client = candidate

        try:
            if stale_warm is not None:
                with contextlib.suppress(Exception):
                    stale_warm.close()
            if previous_thread is not None and previous_thread is not threading.current_thread():
                previous_thread.join(timeout=max(1.0, self._follow_stop_timeout + 5.0))
            if not self._follow_still_valid(directory, stop_event, generation):
                return
            try:
                canonical = self._owned(directory)
            except ValueError:
                return
            aliases = frozenset((directory, canonical))
            with self.lock:
                if self._follow_generation == generation:
                    self._follow_aliases = aliases
            if self._cohere_selected():
                with transaction(canonical):
                    tx = read_metadata(canonical)["transcript"]
                    style = frozen_style(tx, style)
                    if tx.get("jobStyle") != style:
                        update_metadata(canonical, transcript=dict(tx, jobStyle=style), transient=True)
            gate = self.resource_gate
            if gate is not None:
                # D-1283: start the model only when the computer has room; capture never waits.
                gate.reset()
                while not gate.check():
                    if gate.wait(stop_event) or not self._follow_still_valid(directory, stop_event, generation):
                        return
            startup = self._startup_options(stop_event.is_set)
            selected = self.models.choice_for_job(**startup) if self.models else "whistle"
            if not self._follow_still_valid(directory, stop_event, generation):
                return
            expected_identity = recognition_cache_model(selected, self.bundle)
            # Enforce the one-child invariant: claim any idle/warm client under lock,
            # transferring a compatible live worker or reaping incompatible ones off GTK.
            to_close = []
            with self.lock:
                if not self._follow_still_valid(directory, stop_event, generation):
                    return
                candidates = []
                if self._warm_client is not None:
                    candidates.append((self._warm_client, self._warm_client_model))
                    self._discard_warm_client_locked()
                if self.client is not None:
                    candidates.append((self.client, self.client_model))
                    self.client = None
                    self.client_model = None
                for candidate, candidate_model in candidates:
                    if (
                        client is None
                        and candidate_model == selected
                        and self._client_can_follow(candidate)
                        and self._identity_matches_expected(candidate, expected_identity)
                    ):
                        self._follow_client = candidate
                        self._follow_client_model = candidate_model
                        client = candidate
                        client_model = candidate_model
                    else:
                        to_close.append(candidate)
            for stale in to_close:
                with contextlib.suppress(Exception):
                    stale.close()
            if client is None:
                if not self._follow_still_valid(directory, stop_event, generation):
                    return

                for model, start in self._optional_starters(selected):
                    with self.lock:
                        if not self._follow_still_valid(directory, stop_event, generation):
                            return
                        self._follow_client_model = model
                    started = start(self.bundle, register=register_follow_client, **startup)
                    if started is not None:
                        client = started
                        client_model = model
                        break
                if client is None:
                    if not self._follow_still_valid(directory, stop_event, generation):
                        return
                    with self.lock:
                        if not self._follow_still_valid(directory, stop_event, generation):
                            return
                        self._follow_client_model = "whistle"
                    candidate = self.client_factory(self.bundle, timeout=120)
                    register_follow_client(candidate)
                    client_model = "whistle"
                    candidate.start()
            with self.lock:
                if self._follow_generation == generation:
                    self._follow_client_model = client_model
                    self._idle.notify_all()
            if not self._follow_still_valid(directory, stop_event, generation):
                return
            if self.models is not None and self.models.choice_for_job() != client_model:
                return
            if not all(hasattr(client, name) for name in ("start_follow", "poll_follow_event", "stop_follow")):
                return
            if client_model == cohere_model.MODEL_ID:
                client.transcript_style = style
            cache_model = _worker_reported_identity(client) or recognition_cache_model(client_model, self.bundle)
            if not cache_model:
                return
            follow_diarization = (
                self.diarization_models.request(canonical, origin="own")
                if self.diarization_models is not None
                else None
            )
            if follow_diarization is not None:
                live_dirs = list(dict.fromkeys([*self._live_recordings(), str(canonical)]))[:64]
                follow_diarization = dict(follow_diarization, recordingDirectories=live_dirs)
            diar_enabled = follow_diarization is not None
            with self.lock:
                if self._follow_generation == generation:
                    self._follow_diarization_ready = diar_enabled
            if not self._follow_still_valid(directory, stop_event, generation):
                return
            cache_entries = recognition_cache.read(canonical / RECOGNITION_CACHE_FILE, cache_model)
            cache_budget = recognition_cache.CacheBudget(cache_model, cache_entries)
            follow_started = False
            if not stop_event.is_set() and not self.closed:
                live_options = live_speaker_options(follow_diarization)
                client.diarization = follow_diarization
                client.live_speakers = live_options
                try:
                    client.start_follow(canonical, cache_model, poll_interval_ms=self._follow_poll_interval_ms)
                finally:
                    client.diarization = None
                    client.live_speakers = None
                follow_started = True
                pause_follow = getattr(client, "pause_follow", None) if gate is not None else None
                set_live = getattr(client, "set_live_speakers", None) if live_options is not None else None
                live_level = (live_options["diarize"], live_options["voiceprints"]) if live_options else None
                paused = False
                while not stop_event.is_set() and not self.closed:
                    if pause_follow is not None:
                        process = getattr(client, "process", None)
                        allowed = gate.check(getattr(process, "pid", None))
                        if allowed == paused:
                            # D-1283: busy now (or room again): pause or resume recognition only.
                            pause_follow(not allowed)
                            paused = not allowed
                        if set_live is not None:
                            # D118 ladder: shed prints, then speakers; regain them bottom-up.
                            speakers = bool(getattr(gate, "speakers", False))
                            prints = speakers and bool(getattr(gate, "voiceprints", False)) and "voices" in live_options
                            if (speakers, prints) != live_level:
                                set_live(speakers, prints)
                                live_level = (speakers, prints)
                    event = client.poll_follow_event(timeout=0.05)
                    if event is None:
                        continue
                    if event.get("type") == "error":
                        raise RuntimeError(str(event.get("message", "Follower worker failed")))
                    handle_follow_event(event)
            with self.lock:
                drain = (
                    self._follow_drain_requested
                    and not self.closed
                    and not self._any_alias_in(aliases, self._cancelled_meetings)
                    and not self._any_alias_in(aliases, self._stopping_meetings)
                )
            if drain and client is not None and getattr(client, "is_alive", lambda: False)():
                stopped = (
                    client.stop_follow(drain=True, timeout=self._follow_stop_timeout, on_event=handle_follow_event)
                    if follow_started
                    else dict(type="follow-stopped")
                )
                flush_follow_cache()
                if stopped is not None and getattr(client, "is_alive", lambda: False)():
                    with self.lock:
                        if (
                            not self.closed
                            and self._follow_generation == generation
                            and not self._any_alias_in(aliases, self._cancelled_meetings)
                            and not self._any_alias_in(aliases, self._stopping_meetings)
                        ):
                            old_warm = self._discard_warm_client_locked()
                            self._warm_client = client
                            self._warm_client_model = client_model
                            self._warm_diarization_ready = diar_enabled
                            self._warm_directory = directory
                            self._warm_aliases = aliases
                            client = None
                        else:
                            old_warm = None
                    if old_warm is not None:
                        with contextlib.suppress(Exception):
                            old_warm.close()
        except CancelledError:
            pass
        except Exception as error:
            LOG.warning("Session follower stopped cleanly (capture unaffected): %s", error)
        finally:
            flush_follow_cache()
            if client is not None:
                if hasattr(client, "cancel"):
                    client.cancel()
                with contextlib.suppress(Exception):
                    client.close()
            with self.lock:
                if self._follow_generation == generation:
                    self._follow_directory = None
                    self._follow_aliases = frozenset()
                    self._follow_client = None
                    self._follow_client_model = None
                    self._follow_diarization_ready = None
                    self._follow_stop_event = None
                    self._follow_thread = None
                    self._follow_drain_requested = False
                    self._idle.notify_all()

    @staticmethod
    def _progress_key(directory) -> Path:
        path = Path(directory)
        try:
            return path.resolve()
        except OSError:
            return path.absolute()

    def live_since(self, directory, cursor=None, limit=None):
        """D-1283: the live partial transcript of a recording (see LiveTranscripts.since)."""
        return self.live.since(directory, cursor, limit)

    def live_speakers(self, directory, revision=None):
        """D118: a snapshot of the live speakers of a recording (see LiveTranscripts.speakers)."""
        return self.live.speakers(directory, revision)

    def has_live_transcript(self, directory) -> bool:
        return self.live.has(directory)

    def progress_for(self, directory) -> TranscriptionProgress | None:
        if not self._progress:
            return None
        path = Path(directory)
        if (found := self._progress.get(path)) is not None:
            return found
        abs_path = path.absolute()
        if (found := self._progress.get(abs_path)) is not None:
            return found
        with self.lock:
            for token, aliases in self._job_aliases.items():
                if abs_path == token or abs_path in aliases:
                    if (found := self._progress.get(token)) is not None:
                        return found
                    for alias in aliases:
                        if (found := self._progress.get(alias)) is not None:
                            return found
        return None

    def _set_progress(
        self,
        directory,
        value: TranscriptionProgress,
        *,
        key: Path | None = None,
        notify: bool = True,
        reset: bool = False,
    ) -> None:
        abs_path = Path(directory).absolute()
        resolved = key if key is not None else self._progress_key(directory)
        if self.closed or directory in self._cancelled_meetings or directory in self._stopping_meetings:
            return
        if (
            not reset
            and (existing := self._progress.get(resolved)) is not None
            and _STEP_RANK.get(value.step, -1) < _STEP_RANK.get(existing.step, -1)
        ):
            value = TranscriptionProgress(
                step=existing.step,
                fraction=max(existing.fraction, value.fraction),
                audio_done_ms=max(existing.audio_done_ms, value.audio_done_ms),
                words_so_far=max(existing.words_so_far, value.words_so_far),
                eta_minutes=value.eta_minutes,
                resuming=existing.resuming or value.resuming,
                has_speaker_stage=(
                    value.has_speaker_stage if value.has_speaker_stage is not None else existing.has_speaker_stage
                ),
                speakers_done_ms=max(existing.speakers_done_ms, value.speakers_done_ms),
                speakers_total_ms=max(existing.speakers_total_ms, value.speakers_total_ms),
            )
        if self._progress.get(resolved) == value and self._progress.get(abs_path) == value:
            return
        self._progress[resolved] = value
        self._progress[abs_path] = value
        if notify:
            self.progress_changed(directory)

    def _clear_progress_locked(self, directory, *, key: Path | None = None, aliases=()) -> None:
        path = Path(directory)
        self._progress.pop(path, None)
        self._progress.pop(path.absolute(), None)
        if key is not None:
            self._progress.pop(key, None)
        for alias in aliases:
            self._progress.pop(alias, None)

    def transcribing(self, directory):
        """Whether a job for this meeting is queued or running (it may re-diarize)."""
        with self.lock:
            return Path(directory).absolute() in self.pending

    def stopping_meeting(self, directory) -> bool:
        """In-memory check (zero filesystem IO) for whether directory is stopping."""
        path = Path(directory).absolute()
        with self.lock:
            if path in self._stopping_meetings:
                return True
            for token, aliases in self._job_aliases.items():
                if (token == path or path in aliases) and (
                    token in self._stopping_meetings or self._any_alias_in(aliases, self._stopping_meetings)
                ):
                    return True
            return False

    def enqueue(self, directory, *, resume=False):
        directory = Path(directory).absolute()
        with self.lock:
            if self.closed or directory in self._cancelled_meetings or directory in self._stopping_meetings:
                return False
            if directory in self.pending:
                if resume and directory not in self._job_futures:
                    self._resume_pending.add(directory)
                return False
            self._queued_styles[directory] = self.style_preference()
            self.pending.add(directory)
            self._set_progress(
                directory, TranscriptionProgress(step="reading"), key=directory, notify=False, reset=True
            )
            if self._active_directory in self._background_voices and self.client:
                self.client.cancel()
            future = self.preparer.submit(self._mark_queued, directory, resume)
            self._prepare_futures[directory] = future
        future.add_done_callback(lambda f: self._prepared(directory, f))
        return True

    def preparing(self):
        """Accepted jobs whose durable queue intent has not finished saving."""
        with self.lock:
            return any(not future.done() for future in self._prepare_futures.values())

    def _owned(self, directory):
        if not self._explicit_root:
            from .library_location import owned_directory

            return owned_directory(directory)
        canonical = directory.resolve()
        from .library_publication import root_for

        if (
            directory.is_symlink()
            or canonical.parent != self.root.resolve()
            and root_for(directory) != self.root.resolve()
            or not meeting_id(canonical)
        ):
            raise ValueError("Transcription may only write inside the configured Library")
        return canonical

    def _mark_queued(self, directory, resume):
        with self._job_scope(directory), transaction(directory):
            self._check_open()
            canonical = self._owned(directory)
            with mutation(canonical):
                return self._mark_queued_locked(directory, canonical, resume)

    def _record_job_alias(self, token: Path, destination: Path) -> None:
        extra = frozenset((Path(destination).absolute(), self._canonical_follow_dir(destination)))
        with self.lock:
            merged = self._job_aliases.get(token, frozenset((token,))) | extra
            self._job_aliases[token] = merged
            self.live.link(merged)  # Its own leaf lock: never takes self.lock.
            if getattr(self._context, "directory", None) == token:
                self._context.aliases = getattr(self._context, "aliases", frozenset()) | merged

    def _mark_queued_locked(self, raw_directory, canonical, resume):
        self._check_open()
        self._record_job_alias(raw_directory, canonical)
        dir_aliases = frozenset((raw_directory, canonical))
        with self.lock:
            if (initial := self._progress.get(raw_directory)) is not None:
                self._progress.setdefault(canonical, initial)
            if self._follow_directory is not None and not self._any_alias_in(dir_aliases, self._follow_aliases):
                self._signal_follower_stop_locked(drain=False, cancel_client=True)
        directory = canonical
        scanner = LibraryScanner.for_meeting(canonical)
        meeting = next(m for m in scanner.scan(changed_directories={canonical}).meetings if m.directory == canonical)
        metadata = read_metadata(directory)
        if (
            not meeting.metadata_editable
            or not meeting.has_audio
            or meeting.origin == "own"
            and not any(t.frames for t in meeting.tracks)
            and meeting.audio_file is None
        ):
            return None
        from .library_publication import root_for

        prior = saved_transcript(directory, metadata, meeting=meeting)
        tx = dict(prior)
        if prior["status"] == "done":
            tx["replacingDefault"] = True
            if meeting.published_file is None:
                # A Received no-speech retry has no published journal to roll back to.
                tx["previousTranscript"] = prior
                if (prior.get("reference") or {}).get("kind") == "sidecar":
                    body = transcript_snapshot(directory)
                    if body is None or body["items"]:
                        return None
                    tx["previousBody"] = body
        tx["queuedModel"] = self.models.snapshot()["selected"] if hasattr(self.models, "snapshot") else "whistle"
        if tx["queuedModel"] == cohere_model.MODEL_ID:
            preference = self._queued_styles.get(raw_directory) or self.style_preference()
            paused = (
                prior["status"] == "none"
                and prior.get("model") == cohere_model.MODEL_TAG
                and (recognition_cache.present(directory) or _retained_snapshot(directory) is not None)
            )
            tx["jobStyle"] = frozen_style(prior, preference, paused=paused)
        else:
            tx.pop("jobStyle", None)
        partial_style = tx.pop("partialStyle", prior.get("jobStyle"))
        reset_partial = prior["status"] == "failed" and partial_style != tx.get("jobStyle")
        metadata = dict(metadata, transcript=tx)
        if root_for(directory) is not None and meeting.published_file is None:
            if meeting.capture_state in ("completed", "interrupted"):
                update_metadata(
                    directory,
                    transcript=dict(metadata["transcript"], status="queued", reference=REFERENCE),
                    etaMinutes=None,
                    error=None,
                    before_commit=self._check_open,
                    transient=True,
                )
            return None  # Publication/recovery makes this durable intent runnable.
        if (
            meeting.transcript not in ("none", "failed")
            and not meeting.no_speech
            and not (resume and meeting.transcript in ("queued", "running"))
        ):
            return None
        if meeting.published_file is not None and not directory.exists():
            from .library_v2.fsutil import fsync_dir

            directory.mkdir(mode=0o700)
            fsync_dir(directory.parent)
            atomic_json(directory / "meeting.json", dict(metadata, transcript=prior), before_commit=self._check_open)
        replacing = prior["status"] == "done"
        if replacing and (meeting.origin == "received" or meeting.published_file is not None):
            # An imported or published result can have scratch from an abandoned
            # replacement. A local capture may instead have a warm cache (D121).
            self._check_open()
            _discard_recognition_cache(directory)
            if recognition_cache.present(directory):
                raise OSError("Could not clear previous transcription cache")
        exists = (directory / "transcript.json").exists()

        def reset_body():
            atomic_json(
                directory / "transcript.json",
                dict(format="cassini.words.v1", language="und", items=[]),
                before_commit=self._check_open,
            )

        # A local sidecar is the saved result. A new sidecar would also
        # invalidate legacy recovery. Save rollback intent first in both cases.
        delay_reset = replacing and ("previousBody" in tx or not exists)
        if not delay_reset and (replacing or reset_partial or not exists):
            reset_body()
        update_metadata(
            directory,
            transcript=dict(metadata["transcript"], status="queued", reference=REFERENCE),
            transient=True,
            etaMinutes=None,
            error=None,
            before_commit=self._check_open,
        )
        if delay_reset:
            reset_body()
        # A failed body is kept unreferenced (D67.2). Once queued, it is referenced again.
        # How many of its words the job retains is read from that sidecar when it
        # starts (_retained_count), not from these words: a published meeting shows
        # its file's words. An explicit retry follows the same rule as auto-resume.
        meeting = next(m for m in scanner.scan(changed_directories={canonical}).meetings if m.directory == canonical)
        if meeting.words or recognition_cache.present(canonical):
            # D121 (D-1411): Resume says Resuming from the first frame, before the job starts.
            with self.lock:
                for key in (raw_directory, canonical):
                    if (queued := self._progress.get(key)) is not None and not queued.resuming:
                        self._progress[key] = replace(queued, resuming=True)
        return meeting, metadata

    def _prepared(self, directory, future):
        try:
            prepared = future.result()
        except CancelledError:
            self._completed(directory)
        except Exception as error:
            if not self.closed:
                self._failed(directory, error)
            self._completed(directory)
        else:
            if prepared is None:
                retry = None
                retired = False
                with self.lock:
                    if (
                        directory in self._resume_pending
                        and not self.closed
                        and directory not in self._cancelled_meetings
                        and directory not in self._stopping_meetings
                    ):
                        self._resume_pending.discard(directory)
                        retry = self.preparer.submit(self._mark_queued, directory, True)
                        self._prepare_futures[directory] = retry
                    else:
                        retired = self._retire_locked(directory)
                if retry is not None:
                    retry.add_done_callback(lambda f: self._prepared(directory, f))
                    return
                if retired:
                    self.finished(directory)
            else:
                # The durable queue intent and its Future are both complete
                # before GTK observes this change and considers a restart.
                self.changed(directory)
                retired = False
                with self.lock:
                    self._resume_pending.discard(directory)
                    if (
                        not self.closed
                        and directory not in self._cancelled_meetings
                        and directory not in self._stopping_meetings
                    ):
                        self._prepare_futures.pop(directory, None)
                        job_future = self.executor.submit(self._job, directory, *prepared)
                        self._job_futures[directory] = job_future
                        job_future.add_done_callback(lambda f: self._completed(directory, job_future=f))
                        return
                    retired = self._retire_locked(directory)
                if retired:
                    self.finished(directory)

    def _retire_locked(self, directory, *, job_future=None, progress_key=None):
        if directory not in self.pending:
            return False
        if job_future is not None and self._job_futures.get(directory) is not job_future:
            return False
        self.pending.remove(directory)
        self._queued_styles.pop(directory, None)
        self._resume_pending.discard(directory)
        self._prepare_futures.pop(directory, None)
        self._job_futures.pop(directory, None)
        aliases = self._job_aliases.pop(directory, ())
        self._clear_progress_locked(directory, key=progress_key, aliases=aliases)
        # D-1283: the job wrote (or failed to write) the real transcript; the preview is done.
        self.live.clear(directory, *aliases, *((progress_key,) if progress_key is not None else ()))
        self._idle.notify_all()
        return True

    def _completed(self, directory, *, job_future=None):
        with self.lock:
            retired = self._retire_locked(directory, job_future=job_future)
        if retired:
            self.finished(directory)

    def _restore_default(self, directory, tx, check):
        if tx.get("replacingDefault") is not True:
            return False
        from .meeting_store import published_metadata

        published = published_metadata(directory)
        prior = published["transcript"] if published else tx.get("previousTranscript")
        if not isinstance(prior, dict) or prior.get("status") != "done":
            return False
        reference = prior.get("reference")
        kind = reference.get("kind") if isinstance(reference, dict) else None
        if published is None and kind == "sidecar":
            body = tx.get("previousBody")
            if not isinstance(body, dict) or "items" not in body or body["items"] not in (None, []):
                raise ValueError("Missing prior transcription snapshot")
            try:
                atomic_json(directory / "transcript.json", body, before_commit=check)
            except OSError:
                # Queue setup can fail before it changes the saved sidecar.
                # A blocked write is safe only when that body is still intact.
                if transcript_snapshot(directory) != body:
                    raise
        update_metadata(directory, transcript=prior, etaMinutes=None, error=None, transient=True, before_commit=check)
        # Leave working data intact if the metadata commit failed. Once the
        # saved result is authoritative, cleanup errors cannot demote it.
        if published is not None or kind == "embedded":
            with contextlib.suppress(OSError):
                (directory / "transcript.json").unlink(missing_ok=True)
        _discard_recognition_cache(directory)
        return True

    def _failed(self, directory, error):
        if self.closed or directory in self._cancelled_meetings:
            return
        LOG.warning("Meeting transcription failed: %s", error)
        try:
            directory = self._owned(directory)
            with mutation(directory):
                self._check_open()
                # D67.2: a failed transcript shows no words because the file says so.
                # The partial transcript.json stays, unreferenced, for Try again,
                # which references it again when it queues (_mark_queued). No body
                # goes to a published Zirmeto file either: its default transcript
                # keeps what it held, so no reader sees the partial words.
                tx = saved_transcript(directory, read_metadata(directory))
                if tx["status"] == "done":
                    return  # Preparation failed before a replacement became durable.
                if not self._restore_default(directory, tx, self._check_open):
                    style = tx.get("jobStyle")
                    tx = dict(status="failed", reference=None)
                    if style:
                        tx["partialStyle"] = style
                    update_metadata(
                        directory,
                        transcript=tx,
                        etaMinutes=None,
                        error=dict(id="transcribe-failed", action="Try again"),
                        before_commit=self._check_open,
                    )
            self.changed(directory)
        except CancelledError:
            return
        except (OSError, ValueError):
            LOG.exception("Could not preserve failed transcription state")

    def _job(self, directory, meeting, metadata):
        try:
            with self._job_scope(directory, owner=True):
                self._job_body(directory, meeting, metadata)
        except CancelledError:
            self._completed(directory)

    def _job_body(self, directory, meeting, metadata):
        try:
            if self.closed:
                return
            self._record_job_alias(directory, meeting.directory)
            self._run(meeting, metadata)
        except CancelledError:
            if self.client:
                self.client.close()
                self.client = None
                self.client_model = None
            raise
        except Exception as error:
            if not isinstance(error, CancelledError):
                self._failed(directory, error)
            if self.client:
                self.client.close()
                self.client = None
                self.client_model = None
        finally:
            self._completed(directory)

    def _live_recordings(self):
        try:
            return [str(directory) for directory in self.recordings()][:64]
        except Exception:
            # The 1 GiB floor still applies in the worker.
            LOG.exception("Could not list live recordings for the disk budget")
            return []

    def _run(self, meeting, metadata):
        started = self.clock()
        self._check_open()
        directory = meeting.directory
        progress_key = self._progress_key(directory)
        duration_ms = max(0, int(meeting.duration_ms or 0))
        single_track_done_ms = max((w.end_ms for w in meeting.words), default=0)
        initial_done_ms = single_track_done_ms if len(getattr(meeting, "tracks", ()) or ()) <= 1 else 0
        # D121 (D-1411): kept words or a warm recognition cache make this a resume:
        # "Resuming", and Audio done never drops back to 0:00 above Words so far.
        resuming = bool(meeting.words) or recognition_cache.present(directory)
        run_progress = TranscriptionProgress(
            step="reading",
            fraction=0.02,
            audio_done_ms=min(duration_ms, initial_done_ms) if duration_ms > 0 else initial_done_ms,
            words_so_far=len(meeting.words),
            eta_minutes=None,
            resuming=resuming,
        )
        self._set_progress(directory, run_progress, key=progress_key, notify=False, reset=True)
        # Drain/handoff a matching session follower cleanly, or preempt any other follower.
        self._wait_follower_stopped(drain_for=directory)
        # Select on this owner thread when the job starts, never at enqueue.
        from .parakeet_model import MODEL_ID, MODEL_TAG

        startup = self._startup_options(self._job_cancelled)
        selected = self.models.choice_for_job(**startup) if self.models else "whistle"
        tx = metadata["transcript"]
        job = {key: tx[key] for key in ("replacingDefault", "previousTranscript", "previousBody") if key in tx}

        def mark_running(model):
            if model == cohere_model.MODEL_ID:
                tag = cohere_model.MODEL_TAG
                job["jobStyle"] = tx.get("jobStyle") or self.style_preference()
            else:
                tag = MODEL_TAG if model == MODEL_ID else "whistle"
                job.pop("jobStyle", None)
            update_metadata(
                directory,
                transcript=dict(status="running", reference=REFERENCE, model=tag, **job),
                transient=True,
                etaMinutes=None,
                error=None,
                before_commit=self._check_open,
            )
            self.changed(directory)
            return tag

        tag = mark_running(selected)
        warm = self._claim_warm_client(selected, directory)
        if warm is not None:
            if self.client is not None and self.client is not warm:
                self.client.close()
                self.client = None
            try:
                self._register_client(warm)
            except BaseException:
                with contextlib.suppress(Exception):
                    warm.close()
                raise
            self.client_model = selected
        else:
            if self.client and (
                self.client_model != selected
                or selected == MODEL_ID
                or selected == cohere_model.MODEL_ID
                and not self.client.is_alive()
                or not self._identity_matches_expected(self.client, recognition_cache_model(selected, self.bundle))
            ):
                self.client.close()
                self.client = None
            if self.client is None:
                for model, start in self._optional_starters(selected):
                    self.client = start(self.bundle, register=self._register_client, **startup)
                    if self.client is not None:
                        self.client_model = model
                        break
            if self.client is None:
                client = self.client_factory(self.bundle, timeout=120)
                self._register_client(client)
                self.client_model = "whistle"
                self.client.start()
        if self.client_model != selected:
            tag = mark_running(self.client_model)
        if tag == cohere_model.MODEL_TAG:
            self.client.transcript_style = job["jobStyle"]
        source_diagnostics = []
        if meeting.origin == "received" or meeting.audio_file is not None and not meeting.tracks:
            tracks = [
                dict(
                    id="received",
                    path=str(meeting.audio_file),
                    format="opus",
                    offsetMs=0,
                    speaker="track-original",
                    kind="original",
                    frames=int((meeting.duration_ms or 0) * 16),
                    sampleRate=16000,
                )
            ]
            speakers = {"track-original": dict(id="track-original", name=None, provenance="unnamed", colourIndex=0)}
            # D64: the tracks the file lists keep their ids.
            reserved = reserved_speakers(meeting) | set(speakers)
        else:
            from .silent_tracks import silent

            # D56: only this attempt measures; it writes the list the voice step reads.
            tracks, speakers = prepare_tracks(
                meeting, diagnostics=source_diagnostics, silent=lambda track: silent(track, self._check_open)
            )
            reserved = reserved_speakers(meeting, tracks)
        if not tracks:
            raise ValueError("Meeting has no complete audio frames")
        by_track = {track["id"]: track for track in tracks}
        retained_words = _retained_count(directory)
        publisher = TranscriptPublisher(directory, existing_count=retained_words, check_active=self._check_not_trashed)
        audible_samples = {
            track["id"]: max(
                0, int((track.get("frames") or 0) * 16000 // max(1, int(track.get("sampleRate") or 16000)))
            )
            for track in tracks
            if track.get("silent") is not True
        }
        total_16k = sum(audible_samples.values())
        done_by_track = dict.fromkeys(audible_samples, 0)
        retained_done_ms = single_track_done_ms if len(audible_samples) <= 1 else 0
        if duration_ms <= 0 and total_16k > 0:
            duration_ms = max(
                (
                    int((track.get("offsetMs") or 0) + (audible_samples.get(track["id"], 0) * 1000 // 16000))
                    for track in tracks
                ),
                default=0,
            )
        if meeting.words and len(audible_samples) > 1 and total_16k > 0:
            # D121 (D-1411): each track starts where its kept words end, so a resumed
            # multi-track job's Audio done starts from that combined work, not 0:00.
            for track_id, covered in retained_coverage(meeting.words, tracks).items():
                if track_id in done_by_track:
                    done_by_track[track_id] = covered
            if duration_ms > 0:
                retained_done_ms = round(duration_ms * min(1.0, sum(done_by_track.values()) / total_16k))
        cache_model = _worker_reported_identity(self.client) or recognition_cache_model(self.client_model, self.bundle)
        cache_entries = recognition_cache.read(directory / RECOGNITION_CACHE_FILE, cache_model) if cache_model else {}
        cache_budget = recognition_cache.CacheBudget(cache_model, cache_entries) if cache_model else None
        cache_dirty = False

        def record_cache(entry):
            nonlocal cache_dirty
            if cache_budget is None or not isinstance(entry, dict):
                return
            key = entry.get("key")
            value = {name: entry.get(name) for name in ("sampleCount", "text", "language", "relativeWords")}
            if not cache_budget.try_add(key, value):
                return
            cache_dirty = True

        def flush_cache():
            nonlocal cache_dirty
            if not cache_dirty or not cache_entries:
                return
            self._check_not_trashed()
            atomic_json(
                directory / RECOGNITION_CACHE_FILE,
                recognition_cache.document(cache_model, cache_entries),
                before_commit=self._check_not_trashed,
            )
            recognition_cache.remove_journal(directory)
            cache_dirty = False

        diarization = (
            self.diarization_models.request(directory, origin=meeting.origin) if self.diarization_models else None
        )
        live = self._live_recordings()
        if diarization is not None:
            diarization = dict(diarization, recordingDirectories=live)
        from .capture_facts import (
            offsets_assumed_zero,
            recognition_fallback,
            separation_result,
            separation_unavailable,
            silent_tracks,
            writing_details,
        )

        separation = separation_unavailable(self.diarization_models, tracks, meeting.origin)
        voices_options, voice_generation = None, None
        if diarization is not None and self.voice_models and self.voice_store:
            try:
                state = self.voice_store.refresh()
                if not state["readOnly"]:
                    voice_generation = state["generation"]
                    voices_options = self.voice_models.request(directory, origin=meeting.origin)
            except (OSError, ValueError):
                LOG.exception("Saved voices unavailable; keeping ordinary speaker names")
        if separation["reason"] == "notApplicable":
            diarization = None
        self.client.keep_for_voices = voices_options is not None
        # D121 (D-1411): the checklist lists Speakers & matching only when it will run:
        # an eligible diarization group, or a saved-voices pass.
        has_speaker_stage = voices_options is not None or (
            diarization is not None and separation["reason"] != "notApplicable"
        )
        speakers_end = 0.95 if voices_options is not None else 0.97
        self.client.diarization = diarization
        self.client.recognition_cache = (
            dict(path=str(directory / RECOGNITION_CACHE_FILE), model=cache_model) if cache_model else None
        )
        turn_groups = {}
        reused_groups = set()
        recognised_summary = None
        replacement = job.get("replacingDefault") is True
        recognised_names = {}
        sources = {}

        def advance_progress(
            *,
            step: str | None = None,
            fraction: float | None = None,
            audio_done_ms: int | None = None,
            words_so_far: int | None = None,
            eta_minutes: object = _KEEP_ETA,
            speakers_done_ms: int | None = None,
            speakers_total_ms: int | None = None,
        ) -> None:
            nonlocal run_progress
            next_step = run_progress.step
            if step is not None and _STEP_RANK.get(step, -1) > _STEP_RANK.get(next_step, -1):
                next_step = step
            next_fraction = run_progress.fraction if fraction is None else max(run_progress.fraction, float(fraction))
            raw_done = (
                run_progress.audio_done_ms
                if audio_done_ms is None
                else max(run_progress.audio_done_ms, int(audio_done_ms))
            )
            next_done = min(duration_ms, raw_done) if duration_ms > 0 else raw_done
            next_words = (
                run_progress.words_so_far
                if words_so_far is None
                else max(run_progress.words_so_far, retained_words, int(words_so_far))
            )
            next_eta = run_progress.eta_minutes if eta_minutes is _KEEP_ETA else eta_minutes
            next_speakers_total = max(run_progress.speakers_total_ms, int(speakers_total_ms or 0))
            next_speakers_done = max(run_progress.speakers_done_ms, int(speakers_done_ms or 0))
            if next_speakers_total > 0:
                next_speakers_done = min(next_speakers_total, next_speakers_done)
            updated = TranscriptionProgress(
                step=next_step,
                fraction=next_fraction,
                audio_done_ms=next_done,
                words_so_far=next_words,
                eta_minutes=next_eta,
                resuming=run_progress.resuming,
                has_speaker_stage=has_speaker_stage,
                speakers_done_ms=next_speakers_done,
                speakers_total_ms=next_speakers_total,
            )
            if updated == run_progress:
                return
            run_progress = updated
            self._set_progress(directory, updated, key=progress_key)

        # D121: the step list and a resumed job's kept coverage show before the first worker message.
        advance_progress(audio_done_ms=retained_done_ms if retained_done_ms > 0 else None)

        def speaker_stage(value):
            """D121: the diarizer's checked / total group audio, when its message carries them."""
            done_ms, total_ms = value.get("speakersDoneMs"), value.get("speakersTotalMs")
            if type(done_ms) is not int or type(total_ms) is not int or total_ms <= 0 or done_ms < 0:
                return None, None
            return min(done_ms, total_ms), total_ms

        def speakers_fraction(done_ms, total_ms):
            """D121: Speakers & matching moves the bar from 90% towards its end, never frozen."""
            if total_ms is None:
                return 0.92
            return 0.90 + (speakers_end - 0.90) * (done_ms / total_ms)

        def progress(value):
            nonlocal recognised_summary
            if self.closed or directory in self._cancelled_meetings or directory in self._stopping_meetings:
                raise CancelledError()
            if "cacheEntry" in value:
                record_cache(value["cacheEntry"])
            msg_type = value["type"]
            if msg_type == "planning":
                advance_progress(
                    step="preparing",
                    fraction=0.04,
                    words_so_far=retained_words,
                )
                return
            if msg_type == "planned":
                advance_progress(
                    step="words",
                    fraction=0.08,
                    words_so_far=retained_words,
                    eta_minutes=value.get("etaMinutes"),
                )
            elif msg_type == "recognised":
                recognised_summary = value["summary"]
                advance_progress(
                    step="speakers" if has_speaker_stage else "saving",
                    fraction=0.90 if has_speaker_stage else 0.96,
                    audio_done_ms=duration_ms if duration_ms > 0 else None,
                    words_so_far=len(publisher.words),
                    eta_minutes=value.get("etaMinutes", _KEEP_ETA),
                )
            elif msg_type == "diarizing":
                done_ms, total_ms = speaker_stage(value)
                advance_progress(
                    step="speakers",
                    fraction=speakers_fraction(done_ms, total_ms),
                    audio_done_ms=duration_ms if duration_ms > 0 else None,
                    words_so_far=len(publisher.words),
                    eta_minutes=value.get("etaMinutes", _KEEP_ETA),
                    speakers_done_ms=done_ms,
                    speakers_total_ms=total_ms,
                )
            if msg_type == "diarized":
                from .worker_diarization import valid_group

                group_id = value["groupId"]
                if value["first"]:
                    if value.get("reused") is True:
                        reused_groups.add(group_id)
                    turn_groups[group_id] = dict(
                        id=group_id,
                        durationMs=value["durationMs"],
                        inputSHA256=value["inputSHA256"],
                        turns=[],
                        final=False,
                    )
                group = turn_groups[group_id]
                if len(group["turns"]) + len(value["turns"]) > 100000:
                    raise ValueError("Diarization turn limit exceeded")
                group["turns"].extend(value["turns"])
                group["final"] = value["final"]
                if group["final"] and not valid_group(group):
                    raise ValueError("Invalid diarization result")
                # D-1270: a finished group takes its heartbeat's ETA off the
                # header and popover, not just off meeting.json.
                done_ms, total_ms = speaker_stage(value)
                advance_progress(
                    step="speakers",
                    fraction=speakers_fraction(done_ms, total_ms),
                    audio_done_ms=duration_ms if duration_ms > 0 else None,
                    words_so_far=len(publisher.words),
                    eta_minutes=value.get("etaMinutes", _KEEP_ETA),
                    speakers_done_ms=done_ms,
                    speakers_total_ms=total_ms,
                )
                return
            if msg_type == "progress":
                track_id = value["trackId"]
                track = by_track[track_id]
                for word in value["words"]:
                    if (
                        type(word["startMs"]) is not int
                        or type(word["endMs"]) is not int
                        or not 0 <= word["startMs"] <= word["endMs"]
                        or not word["text"]
                    ):
                        raise ValueError("Invalid timed recognition item")
                publisher.add(value["words"], track["speaker"], value["trackOrder"], value["language"])
                published = publisher.flush()
                if published:
                    flush_cache()
                seg = value.get("segment")
                if isinstance(seg, dict) and isinstance(seg.get("endSample"), int):
                    end_sample = max(0, seg["endSample"])
                    if track_id in done_by_track:
                        cap = audible_samples[track_id]
                        done_by_track[track_id] = max(
                            done_by_track[track_id], min(cap, end_sample) if cap > 0 else end_sample
                        )
                    seg_end_ms = int((track.get("offsetMs") or 0) + (end_sample * 1000 // 16000))
                else:
                    seg_end_ms = max((w["endMs"] for w in value["words"]), default=0)
                    if track_id in done_by_track and seg_end_ms > 0:
                        rel_ms = max(0, seg_end_ms - int(track.get("offsetMs") or 0))
                        cap = audible_samples[track_id]
                        est_samples = rel_ms * 16
                        done_by_track[track_id] = max(
                            done_by_track[track_id], min(cap, est_samples) if cap > 0 else est_samples
                        )
                if total_16k > 0:
                    work_ratio = min(1.0, sum(done_by_track.values()) / total_16k)
                elif duration_ms > 0 and len(audible_samples) <= 1:
                    work_ratio = min(1.0, max(retained_done_ms, seg_end_ms) / duration_ms)
                else:
                    work_ratio = 0.5
                if len(audible_samples) == 1:
                    est_done_ms = max(retained_done_ms, seg_end_ms)
                elif duration_ms > 0:
                    est_done_ms = max(retained_done_ms, round(duration_ms * work_ratio))
                else:
                    est_done_ms = retained_done_ms
                words_span = 0.80 if (diarization is not None or voices_options is not None) else 0.86
                frac = min(0.95, 0.08 + words_span * work_ratio)
                advance_progress(
                    step="words",
                    fraction=frac,
                    audio_done_ms=est_done_ms,
                    words_so_far=len(publisher.words),
                    eta_minutes=value["etaMinutes"],
                )
            else:
                published = False
            updated = update_progress_metadata(
                directory, speakers, etaMinutes=value["etaMinutes"], check_active=self._check_open, transient=True
            )
            if published or updated:
                self.changed(directory)

        try:
            try:
                complete = self.client.process_tracks(tracks, progress)
            except Exception as error:
                if self.closed or isinstance(error, CancelledError) or recognised_summary is None:
                    raise
                # Recognition is already complete: a crashing/timed-out native
                # diarizer cannot turn those saved words into a failed job.
                LOG.warning("Diarization worker failed after recognition; keeping D11: %s", error)
                complete = recognised_summary
                self.client.close()
                self.client = self.client_model = None
            if not self.closed and directory not in self._cancelled_meetings:
                flush_cache()
            self._check_open()
            if diarization is not None and complete.get("diarization"):
                from .diarization import apply_transcript, voice_source
                from .worker_diarization import FORMAT, valid_group

                result = complete["diarization"]
                self.diarization_models.measured(result.get("realtimeFactor"))
                groups = [
                    {key: value for key, value in g.items() if key != "final"}
                    for identifier, g in turn_groups.items()
                    if identifier in result["groupIds"] and g["final"] and valid_group(g)
                ]
                if groups:
                    # D64: every listed track's id and lane is taken, readable or not.
                    words, voices = apply_transcript(publisher.words, groups, reserved=reserved)
                    with transaction(directory):
                        if self.closed:
                            raise CancelledError()
                        self._owned(directory)
                        atomic_json(
                            directory / "speaker-turns.json",
                            dict(format=FORMAT, model=result["model"], params=result["params"], groups=groups),
                            before_commit=self._check_open,
                        )
                        # G12: every re-diarized group, conclusive or not, rebinds its old voice names.
                        sources = {g["id"]: voice_source(g["inputSHA256"], g["turns"]) for g in groups}
                        speakers.update(voices)
                        update_progress_metadata(
                            directory,
                            speakers,
                            check_active=self._check_open,
                            transient=True,
                            voice_sources=sources,
                            reserved=reserved,
                        )
                        if voices:
                            publisher.reassign(words)
                if separation["reason"] != "notApplicable":
                    separation = separation_result(result, groups, reused_groups)
                complete.setdefault("diagnostics", []).extend(result.get("diagnostics", []))
            elif diarization is not None and separation["reason"] != "notApplicable":
                separation = dict(status="failed", reason="processingFailed")
            for diagnostic in complete.get("diagnostics", []):
                LOG.warning("Transcription diagnostic: %s", diagnostic)
            self._check_open()
            # A completed transcript is published once, after optional attribution.
            # Until this succeeds the running job remains resumable after restart.
            final_info = complete.get("cohereFinal")
            is_cohere_final = (
                tag == cohere_model.MODEL_TAG
                and isinstance(final_info, dict)
                and final_info.get("profile") in (cohere_model.FINAL_PROFILE, cohere_model.CJK_PROFILE)
            )
            if is_cohere_final:
                publisher.final_language(complete["language"])
            publisher.flush(force=True, complete=True)
            if voices_options and self.client is not None:
                advance_progress(
                    step="speakers",
                    fraction=0.95,
                    audio_done_ms=duration_ms if duration_ms > 0 else None,
                    words_so_far=len(publisher.words),
                    eta_minutes=0,
                )
                try:
                    with transaction(directory):
                        history = read_metadata(directory).get("speakerMerges", [])
                    prints = self.client.voiceprints(
                        tracks,
                        # G14: recordings live now, not at job start: one may have begun while writing down.
                        dict(
                            voices_options,
                            directory=str(directory),
                            speakerMerges=history,
                            recordingDirectories=self._live_recordings(),
                            reservedSpeakers=sorted(reserved),
                        ),
                        self._check_open,
                    )
                    self._check_open()

                    def apply_names(names):
                        with mutation(directory):
                            self._check_open()
                            self._owned(directory)
                            current = read_metadata(directory)
                            if current.get("speakerMerges", []) != history:
                                raise ValueError("Speaker merges changed during voice extraction")
                            if replacement:
                                recognised_names.update(names)
                                return
                            entries = {s["id"]: dict(s) for s in current["speakers"]}
                            for identifier, name in names.items():
                                previous = entries.get(identifier, {})
                                if may_recognise(identifier, previous) and identifier in speakers:
                                    speakers[identifier] = dict(
                                        speakers[identifier], name=name, provenance="recognised"
                                    )
                                    entries[identifier] = speakers[identifier]
                            if list(entries.values()) != current["speakers"]:
                                update_metadata(
                                    directory, speakers=list(entries.values()), before_commit=self._check_open
                                )

                    def voice_active():
                        self._check_open()
                        if read_metadata(directory).get("speakerMerges", []) != history:
                            raise ValueError("Speaker merges changed during voice extraction")

                    def auto_eligible():
                        # commit_job evaluates this under the same metadata lock
                        # held through naming, so a concurrent Clear cannot race it.
                        # D112 (L-86): no voiceprint is kept for a background voice.
                        # D-1220: nor an automatic link for a call-named participant
                        # (it still gets a suggestion), the same rule as apply_names.
                        protected = {
                            s["id"] for s in read_metadata(directory)["speakers"] if not may_recognise(s["id"], s)
                        }
                        if replacement:
                            protected.update(i for i, speaker in speakers.items() if not may_recognise(i, speaker))
                        return prints.keys() - protected

                    self.voice_store.commit_job(
                        directory,
                        prints,
                        voice_generation,
                        check_active=voice_active,
                        apply_names=apply_names,
                        auto_eligible=auto_eligible,
                        voice_sources={s: e["voiceSource"] for s, e in speakers.items() if "voiceSource" in e},
                    )
                except CancelledError:
                    raise
                except Exception:
                    self._check_open()
                    LOG.exception("Saved voice extraction failed; keeping the completed transcript")
                    self.client.close()
                    self.client = self.client_model = None
            facts = dict(
                wallDurationMs=max(0, min(9007199254740991, int((self.clock() - started) * 1000))),
                resumed=(metadata.get("transcript") or {}).get("status") in ("queued", "running"),
                speakerSeparation=separation,
            )
            if tag == cohere_model.MODEL_TAG:
                facts["transcriptStyle"] = job["jobStyle"]
            if is_cohere_final:
                facts["recognitionProfile"] = final_info["profile"]
            segments = complete.get("segments")
            if type(segments) is int and 0 <= segments <= 9007199254740991:
                facts["speechSegments"] = segments
            if source_diagnostics:
                facts["sourceSpansSeparated"] = True
            if (fallback := recognition_fallback(complete.get("fallback"))) is not None:
                facts["recognitionFallback"] = fallback
            if offsets_assumed_zero(tracks):
                facts["offsetsAssumedZero"] = True
            if left_out := silent_tracks(tracks):
                facts["silentTracks"] = left_out
            advance_progress(
                step="saving",
                fraction=0.98,
                audio_done_ms=duration_ms if duration_ms > 0 else None,
                words_so_far=len(publisher.words),
                eta_minutes=0,
            )
            with mutation(directory):
                self._check_open()
                # End facts or other metadata may have arrived while this job ran.
                details = writing_details(read_metadata(directory).get("recordingDetails", {}), facts)
                update_progress_metadata(
                    directory,
                    speakers,
                    transcript=dict(status="done", reference=REFERENCE, model=tag),
                    transcript_body=transcript_snapshot(directory),
                    voice_sources=sources if replacement else None,
                    reserved=reserved if replacement else (),
                    recognised_names=recognised_names,
                    recordingDetails=details,
                    etaMinutes=None,
                    error=None,
                    check_active=self._check_open,
                )
        except BaseException:
            # Keep the useful partial snapshot on real errors or explicit Stop.
            # App shutdown and Trash retain the last published one without starting a write.
            if not self.closed and directory not in self._cancelled_meetings:
                flush_cache()
                flushed = publisher.flush(force=True)
                if publisher.published > 0:
                    update_progress_metadata(
                        directory,
                        speakers,
                        check_active=self._check_not_trashed,
                        transient=True,
                        reserved=reserved,
                    )
                if flushed:
                    self.changed(directory)
            raise
        _discard_recognition_cache(directory)
        self.changed(directory)
        self.completed(tag)
        self._draft_title(directory)
        try:
            self.transcribed(directory)
        except Exception:
            LOG.exception("Could not schedule local summary")
        if self.client_model == cohere_model.MODEL_ID and voices_options is None:
            # Already queued jobs can reuse this session. Release the worker's speech
            # priority lock as soon as the owner executor drains, even on cancellation.
            with self.lock:
                if not self.closed:
                    self.executor.submit(self._release_cohere, self.client)
        elif self.client_model in (MODEL_ID, cohere_model.MODEL_ID):
            self.client.close()
            self.client = None
            self.client_model = None

    def _release_cohere(self, client):
        with self.lock:
            if self.client is not client:
                return
            self.client = self.client_model = None
        client.close()

    def _draft_title(self, directory):
        """D-1532: name an untitled meeting before any optional summary work. Never fails the transcript."""
        from .draft_titles import draft

        try:
            if draft(directory, self._check_open):
                self.changed(directory)
        except CancelledError:
            pass  # Closing, Trash or Stop. The transcript is already saved.
        except Exception:
            LOG.exception("Could not save a draft title")

    def recompute_voices(self, directory, affected, failed):
        token = Path(directory).absolute()
        with self.lock:
            if self.closed or token in self._cancelled_meetings or self.voice_models is None:
                return False
            if not self.voice_models.snapshot().get("ready") or not self.diarization_models.snapshot().get("ready"):
                return False
            if token in self.voice_pending:
                previous, _callback = self._voice_reruns.get(token, (set(), failed))
                self._voice_reruns[token] = previous | set(affected), failed
                return False
            self.voice_pending.add(token)
            if self._follow_directory is not None:
                self._signal_follower_stop_locked(drain=False, cancel_client=True)
            self._submit_voice(token, set(affected), failed)
        return True

    def backfill_voices(self, directory, finished):
        """Admit one historical meeting only while the foreground queue is idle.

        Background completion has no foreground app hold to release. Its
        worker is cancelled if writing down arrives, and Trash uses the same
        per-meeting exclusion as every other voice job.
        """
        token = Path(directory).absolute()
        with self.lock:
            if (
                self.closed
                or self.pending
                or self.voice_pending
                or self._follow_directory is not None
                or token in self._cancelled_meetings
                or self.voice_models is None
                or self.diarization_models is None
                or not self.voice_models.snapshot().get("ready")
                or not self.diarization_models.snapshot().get("ready")
            ):
                return False
            self._background_voices[token] = finished
            self.voice_pending.add(token)
            self._submit_voice(token, None, lambda error: LOG.warning("Historical voice preparation failed: %s", error))
        return True

    def _submit_voice(self, token, affected, failed):
        future = self.executor.submit(self._voice_job, token, affected, failed)
        self._voice_futures[token] = future
        future.add_done_callback(lambda f: self._voice_completed(token) if f.cancelled() else None)

    def _voice_completed(self, token):
        with self.lock:
            if token not in self.voice_pending:
                return
            self.voice_pending.remove(token)
            self._voice_futures.pop(token, None)
            self._voice_reruns.pop(token, None)
            if token not in self.pending:
                self._job_aliases.pop(token, None)
            background = self._background_voices.pop(token, None)
            preempted = background is not None and bool(self.pending)
            self._idle.notify_all()
        if background is None:
            self.finished(token)
        else:
            background(token, preempted)

    def _voice_job(self, token, affected, failed):
        try:
            with self._job_scope(token, owner=True):
                self._voice_job_body(token, affected, failed)
        except CancelledError:
            self._voice_completed(token)

    def _voice_job_body(self, token, affected, failed):
        directory = token
        try:
            self._wait_follower_stopped(drain_for=None)
            with self.lock:
                warm = self._discard_warm_client_locked()
            if warm is not None:
                with contextlib.suppress(Exception):
                    warm.close()
            self._check_open()
            directory = self._owned(directory)
            self._record_job_alias(token, directory)
            state = self.voice_store.refresh()
            if state["readOnly"]:
                return
            meeting = next(
                m
                for m in LibraryScanner.for_meeting(directory).scan(changed_directories={directory}).meetings
                if m.directory == directory
            )
            if not meeting.metadata_editable:
                return
            background = affected is None
            if background and (meeting.lifecycle != "saved" or meeting.transcript != "done" or not meeting.words):
                return
            options = self.voice_models.request(directory, origin=meeting.origin)
            if not options:
                return
            options = dict(options, recordingDirectories=self._live_recordings())
            if background:
                diarization = self.diarization_models.request(directory, origin=meeting.origin)
                if not diarization:
                    return
                options = dict(options, prepareMissing=True, diarization=diarization)
            # D56/D47: the voice step leaves out exactly the tracks the file
            # lists as silent, whoever wrote it; it never measures again.
            listed = recorded_silent_tracks(meeting.metadata or {})
            tracks, _speakers = prepare_tracks(meeting, silent=lambda track: track.id in listed)
            # D64: the write-down's reservations, so no voice takes a listed track's id.
            reserved = reserved_speakers(meeting, tracks)
            if meeting.origin == "received":
                tracks = [
                    dict(
                        id="received",
                        path=str(meeting.audio_file),
                        format="opus",
                        offsetMs=0,
                        speaker="track-original",
                        kind="original",
                        frames=int((meeting.duration_ms or 0) * 16),
                        sampleRate=16000,
                    )
                ]
            if self.client is not None:
                self.client.close()
                self.client = self.client_model = None
            from .voice_models import VoiceJobClient

            with transaction(directory):
                history = read_metadata(directory).get("speakerMerges", [])
            self._register_client(
                VoiceJobClient(self.bundle, options["modelPath"], options["runtimePath"], timeout=120)
            )
            self.client.start()
            prints = self.client.voiceprints(
                tracks,
                dict(options, directory=str(directory), speakerMerges=history, reservedSpeakers=sorted(reserved)),
                self._check_open,
            )
            self._check_open()

            def current():
                self._check_open()
                if read_metadata(directory).get("speakerMerges", []) != history:
                    raise CancelledError()

            if background:
                # No re-matching or transcript/name writes for historical meetings.
                # Only missing prints are added; existing confirmed data/rejections stay.
                # An item stamped for another voice of its id counts as missing (G12).
                cache, _prepared = self.voice_store.preparation(directory)
                affected = prints.keys() - cache["speakers"].keys()
            self.voice_store.recompute(directory, prints, affected, state["generation"], check_active=current)
            self.changed(directory)
        except Exception as error:
            if not self.closed and not isinstance(error, CancelledError):
                LOG.exception("Voice recomputation failed; keeping previous private prints")
                failed(error)
        finally:
            if self.client is not None:
                self.client.close()
                self.client = self.client_model = None
            with self.lock:
                again = self._voice_reruns.pop(token, None)
                if self.closed or token in self._cancelled_meetings:
                    again = None
                if again is not None:
                    self._submit_voice(token, *again)
                else:
                    self._voice_completed(token)

    @contextlib.contextmanager
    def _job_scope(self, directory, *, owner=False):
        aliases = frozenset((directory, self._canonical_follow_dir(directory)))
        self._context.directory = directory
        self._context.aliases = aliases
        self._context.background = owner and directory in self._background_voices
        try:
            with self.lock:
                merged = self._job_aliases.get(directory, frozenset()) | aliases
                self._job_aliases[directory] = merged
                self._context.aliases = merged
                self._check_open()
                if owner:
                    self._active_directory = directory
            yield
        finally:
            with self.lock:
                if owner and self._active_directory == directory:
                    self._active_directory = None
                self._context.directory = None
                self._context.aliases = frozenset()
                self._context.background = False
                self._idle.notify_all()

    def _expand_job_aliases_locked(self, dir_aliases: set[Path]) -> None:
        for token, aliases in self._job_aliases.items():
            if token in dir_aliases or self._any_alias_in(dir_aliases, aliases):
                dir_aliases.add(token)
                dir_aliases.update(aliases)

    def _resolve_candidate_aliases(self, path: Path) -> set[Path]:
        aliases = {path, self._canonical_follow_dir(path)}
        try:
            owned = self._owned(path)
        except (OSError, ValueError, RuntimeError):
            owned = None
        if owned is not None:
            owned_abs = Path(owned).absolute()
            aliases.add(owned_abs)
            aliases.add(self._canonical_follow_dir(owned_abs))
        return aliases

    @contextlib.contextmanager
    def cancel_meeting(self, directory):
        """Worker-only exclusion: cancel this meeting, wait, keep it blocked during Trash."""
        directory = Path(directory).absolute()
        dir_aliases: set[Path] = {directory, self._canonical_follow_dir(directory)}
        checked: set[Path] = set()
        warm = None
        futures = []
        try:
            while True:
                with self.lock:
                    self._expand_job_aliases_locked(dir_aliases)
                    for alias in dir_aliases:
                        self._cancelled_meetings.add(alias)
                        self._resume_pending.discard(alias)
                        self._progress.pop(alias, None)
                    snap_follow, snap_warm = self._follow_directory, self._warm_directory
                    candidates = [directory, *self.pending, *self.voice_pending]
                    if self._active_directory is not None:
                        candidates.append(self._active_directory)
                    if snap_follow is not None:
                        candidates.append(snap_follow)
                    if snap_warm is not None:
                        candidates.append(snap_warm)
                    unseen = [p for p in candidates if p not in checked]
                    if not unseen:
                        futures = [
                            mapping.get(alias)
                            for mapping in (self._prepare_futures, self._job_futures, self._voice_futures)
                            for alias in dir_aliases
                        ]
                        # Cancel while holding the owner lock: a persistent client must not
                        # advance to another meeting between this identity check and cancel.
                        if self._active_directory in dir_aliases and self.client and hasattr(self.client, "cancel"):
                            self.client.cancel()
                        if self._any_alias_in(dir_aliases, self._follow_aliases):
                            self._signal_follower_stop_locked(drain=False, cancel_client=True)
                        warm = (
                            self._discard_warm_client_locked()
                            if self._any_alias_in(dir_aliases, self._warm_aliases)
                            else None
                        )
                        break
                resolved = {p: self._resolve_candidate_aliases(p) for p in unseen}
                checked.update(unseen)
                if directory in resolved:
                    dir_aliases.update(resolved[directory])
                for p_aliases in resolved.values():
                    if p_aliases & dir_aliases:
                        dir_aliases.update(p_aliases)
                with self.lock:
                    if snap_follow in resolved and self._follow_directory == snap_follow:
                        self._follow_aliases = self._follow_aliases | frozenset(resolved[snap_follow])
                    if snap_warm in resolved and self._warm_directory == snap_warm:
                        self._warm_aliases = self._warm_aliases | frozenset(resolved[snap_warm])
            if warm is not None:
                if hasattr(warm, "cancel"):
                    warm.cancel()
                with contextlib.suppress(Exception):
                    warm.close()
            for future in futures:
                if future is not None:
                    future.cancel()
            with self._idle:
                self._idle.wait_for(
                    lambda: (
                        not any(alias in self.pending for alias in dir_aliases)
                        and not any(alias in self.voice_pending for alias in dir_aliases)
                        and self._active_directory not in dir_aliases
                        and not self._any_alias_in(dir_aliases, self._follow_aliases)
                    )
                )
            yield
        finally:
            with self.lock:
                for alias in dir_aliases:
                    self._cancelled_meetings.discard(alias)

    def stop(self, directory, done=lambda: None):
        """Cancel any queued or running transcription for directory and reset its status to none."""
        directory = Path(directory).absolute()
        with self.lock:
            if self.closed or directory in self._cancelled_meetings:
                return False
            stop_aliases: set[Path] = {directory}
            for token, aliases in self._job_aliases.items():
                if directory in aliases:
                    stop_aliases.add(token)
                    stop_aliases.update(aliases)
            if self._matches_aliases(self._follow_aliases, directory):
                stop_aliases.update(self._follow_aliases)
            if self._matches_aliases(self._warm_aliases, directory):
                stop_aliases.update(self._warm_aliases)
            for alias in stop_aliases:
                self._stopping_meetings.add(alias)
                self._resume_pending.discard(alias)
            futures = [
                mapping.get(alias) for mapping in (self._prepare_futures, self._job_futures) for alias in stop_aliases
            ]
            if self._active_directory in stop_aliases and self.client and hasattr(self.client, "cancel"):
                self.client.cancel()
            if self._any_alias_in(stop_aliases, self._follow_aliases):
                self._signal_follower_stop_locked(drain=False, cancel_client=True)
            warm = self._discard_warm_client_locked() if self._any_alias_in(stop_aliases, self._warm_aliases) else None
        if warm is not None:
            self._close_client_async(warm)
        for future in futures:
            if future is not None:
                future.cancel()
        try:
            self._stopper.submit(self._finish_stop, directory, set(stop_aliases), done)
        except RuntimeError:
            with self.lock:
                for alias in stop_aliases:
                    self._stopping_meetings.discard(alias)
            return False
        return True

    def _abort_if_trashed(self, aliases):
        if self.closed or self._any_alias_in(aliases, self._cancelled_meetings):
            raise CancelledError()

    def _finish_stop(self, directory, stop_aliases, done):
        target = None
        changed = False
        dir_aliases: set[Path] = set(stop_aliases)
        checked: set[Path] = set()
        warm = None
        try:
            dir_aliases.add(self._canonical_follow_dir(directory))
            while True:
                with self.lock:
                    self._expand_job_aliases_locked(dir_aliases)
                    for alias in dir_aliases:
                        self._stopping_meetings.add(alias)
                        self._resume_pending.discard(alias)
                    snap_follow, snap_warm = self._follow_directory, self._warm_directory
                    candidates = [directory, *self.pending]
                    if self._active_directory is not None:
                        candidates.append(self._active_directory)
                    if snap_follow is not None:
                        candidates.append(snap_follow)
                    if snap_warm is not None:
                        candidates.append(snap_warm)
                    unseen = [p for p in candidates if p not in checked]
                    if not unseen:
                        futures = [
                            mapping.get(alias)
                            for mapping in (self._prepare_futures, self._job_futures)
                            for alias in dir_aliases
                        ]
                        if self._active_directory in dir_aliases and self.client and hasattr(self.client, "cancel"):
                            self.client.cancel()
                        if self._any_alias_in(dir_aliases, self._follow_aliases):
                            self._signal_follower_stop_locked(drain=False, cancel_client=True)
                        warm = (
                            self._discard_warm_client_locked()
                            if self._any_alias_in(dir_aliases, self._warm_aliases)
                            else None
                        )
                        break
                resolved = {p: self._resolve_candidate_aliases(p) for p in unseen}
                checked.update(unseen)
                if directory in resolved:
                    dir_aliases.update(resolved[directory])
                for p_aliases in resolved.values():
                    if p_aliases & dir_aliases:
                        dir_aliases.update(p_aliases)
                with self.lock:
                    if snap_follow in resolved and self._follow_directory == snap_follow:
                        self._follow_aliases = self._follow_aliases | frozenset(resolved[snap_follow])
                    if snap_warm in resolved and self._warm_directory == snap_warm:
                        self._warm_aliases = self._warm_aliases | frozenset(resolved[snap_warm])
            if warm is not None:
                self._close_client_async(warm)
            for future in futures:
                if future is not None:
                    future.cancel()
            with self._idle:
                self._idle.wait_for(
                    lambda: (
                        self.closed
                        or (
                            not any(alias in self.pending for alias in dir_aliases)
                            and self._active_directory not in dir_aliases
                            and not self._any_alias_in(dir_aliases, self._follow_aliases)
                        )
                    )
                )
            if self.closed or self._any_alias_in(dir_aliases, self._cancelled_meetings):
                return
            target = self._owned(directory)
            dir_aliases.add(target)
            with mutation(target):
                self._abort_if_trashed(dir_aliases)
                current = read_metadata(target)
                tx = dict(current.get("transcript") or {})
                if tx.get("status") in ("queued", "running"):
                    if self._restore_default(target, tx, lambda: self._abort_if_trashed(dir_aliases)):
                        changed = True
                        return
                    prev_ref = tx.get("reference")
                    snapshot = _retained_snapshot(target)
                    if snapshot is not None:
                        ref = REFERENCE
                    elif isinstance(prev_ref, dict) and prev_ref.get("kind") == "embedded":
                        ref = prev_ref
                    else:
                        ref = None
                    tx.pop("queuedModel", None)
                    if snapshot is None and not recognition_cache.present(target):
                        tx.pop("jobStyle", None)
                        tx.pop("model", None)
                    tx["status"] = "none"
                    tx["reference"] = ref
                    update_metadata(
                        target,
                        transcript=tx,
                        transcript_body=snapshot,
                        etaMinutes=None,
                        error=None,
                        before_commit=lambda: self._abort_if_trashed(dir_aliases),
                    )
                    changed = True
        except CancelledError:
            return
        except (OSError, ValueError):
            LOG.exception("Could not save stopped transcription state")
        finally:
            with self.lock:
                for alias in dir_aliases:
                    self._stopping_meetings.discard(alias)
                    self._progress.pop(alias, None)
                self._idle.notify_all()
            if changed and target is not None:
                self.changed(target)
            done()

    def _context_aliases(self):
        aliases = getattr(self._context, "aliases", None)
        if aliases:
            return aliases
        directory = getattr(self._context, "directory", None)
        return frozenset((directory,)) if directory is not None else frozenset()

    def _check_not_trashed(self):
        if self.closed or self._any_alias_in(self._context_aliases(), self._cancelled_meetings):
            raise CancelledError()

    def _job_cancelled(self):
        aliases = self._context_aliases()
        return (
            self.closed
            or self._any_alias_in(aliases, self._cancelled_meetings)
            or self._any_alias_in(aliases, self._stopping_meetings)
            or getattr(self._context, "background", False)
            and bool(self.pending)
        )

    def _check_open(self):
        if self._job_cancelled():
            raise CancelledError()

    def _register_client(self, client):
        with self.lock:
            self._check_open()
            self.client = client

    def close(self):
        """Cancel promptly; callbacks/IO teardown finish off the GTK thread."""
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self._resume_pending.clear()
            self._progress.clear()
            client = self.client
            follow_thread = self._signal_follower_stop_locked(drain=False, cancel_client=True)
            warm = self._discard_warm_client_locked()
            self._idle.notify_all()
        if client and hasattr(client, "cancel"):
            client.cancel()
        if warm and hasattr(warm, "cancel"):
            warm.cancel()
        self.preparer.shutdown(wait=False, cancel_futures=True)
        self.executor.shutdown(wait=False, cancel_futures=True)
        self._stopper.shutdown(wait=False, cancel_futures=True)

        # This cleanup is queued on the owner thread so selector/pipe mutation
        # cannot race process_tracks. It also reaps an idle persistent child.
        def reap():
            if follow_thread is not None and follow_thread is not threading.current_thread():
                follow_thread.join(timeout=5.0)
            if warm is not None:
                with contextlib.suppress(Exception):
                    warm.close()
            if self.client:
                self.client.close()
                self.client = None

        self._close_thread = threading.Thread(
            target=self._reap_after_jobs, args=(reap,), name="ct-transcr-cls", daemon=True
        )
        self._close_thread.start()

    def _reap_after_jobs(self, reap):
        self.preparer.shutdown(wait=True, cancel_futures=True)
        self.executor.shutdown(wait=True, cancel_futures=True)
        self._stopper.shutdown(wait=True, cancel_futures=True)
        reap()
