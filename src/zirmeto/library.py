# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only Library derivation, D6 R1–R10. No GTK, repairs or metadata writes."""

import hashlib
import math
import os
import re
import stat
import threading
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from . import portable, recognition_cache, track_source, ux_formats
from .library_files import FileCache, basename, key
from .library_schema import valid
from .meeting_state import MeetingError, MeetingState
from .meeting_text import reading_turns, speaker_turns
from .meeting_time import import_time, milliseconds, user_start
from .recording_session import KINDS, METADATA_LIMIT, label_text, strict_json
from .refusals import read as read_refusals
from .session_events import meeting_sources, read_events
from .storage_compat import MOVING
from .strings import text
from .transcript import row_text

MAX_JSON = METADATA_LIMIT
_RECOGNITION_CACHE_NAMES = (recognition_cache.FILE, recognition_cache.JOURNAL_FILE)


def library_root(root=None):
    from .library_location import primary

    return Path(root) if root is not None else primary()


def meeting_id(path):
    for prefix in ("Recording-", "Received-"):
        if path.name.startswith(prefix):
            suffix = path.name[len(prefix) :]
            try:
                return suffix if str(UUID(suffix)) == suffix else None
            except ValueError:
                return None
    return None


def legacy_empty_candidate(metadata):
    """Whether an untouched import could have dropped its embedded reference."""
    return (
        metadata.get("received") is not None
        and metadata.get("published") is not True
        and metadata["revision"] == 0
        and metadata["transcript"] == dict(status="none", reference=None)
        and metadata.get("error") is None
        and metadata.get("recordingDetails") is None
    )


def _integer(value):
    return type(value) is int and 0 <= value <= 9007199254740991


def _date(value):
    if not isinstance(value, str):
        return None
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return math.floor(date.astimezone(UTC).timestamp() * 1000) if date.tzinfo else None
    except (ValueError, OverflowError, OSError):
        return None


def _json(stream, _info, limit=MAX_JSON):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("metadata-too-large")
    value = strict_json(data)
    if not isinstance(value, dict):
        raise ValueError("metadata-not-object")
    return value


_wave = track_source.wave_header


def _opus_duration(stream, head, info):
    """Read the final complete EOS page (at most 65307 bytes), not the whole audio."""
    samples = track_source.final_samples(stream, head, info)
    return None if samples is None else samples * 1000 // 48000


def _opus(stream, info):
    head, comments, vendor = portable.read_header(stream)
    embedded = portable.interpret(head, comments, vendor, stream=stream)
    duration = _opus_duration(stream, head, info)
    trusted = embedded.state == portable.State.PLAIN_AUDIO
    if embedded.is_readable and embedded.manifest is not None:
        integrity = embedded.manifest.get("integrity", {})
        try:
            actual = portable.compute_audio_digest(stream)
            trusted = (
                integrity.get("matchPolicy") == "exact-opus-audio-v1"
                and integrity.get("opusAudioSha256") == actual["sha256"]
                and all(integrity.get(k) == actual[k] for k in ("channels", "sampleCount", "durationMs"))
                and integrity.get("sampleRate") == 48000
            )
        except ValueError:
            trusted = False
    return embedded, duration, trusted, {}, info.st_size


@dataclass(frozen=True)
class Diagnostic:
    path: Path
    code: str


@dataclass(frozen=True)
class CaptureTrack:
    path: Path
    frames: int
    sample_rate: int
    start_offset_ms: int | float | None
    ended: bool | None
    channels: int = 1
    id: str | None = None
    kind: str = "unknown"
    source_track_id: str | None = None
    # S-12 §5: "pcm" (v1 WAV) or "opus" (compacted). frames/sample_rate stay the
    # source metadata; readers decode pcm_frames at pcm_rate.
    codec: str = "pcm"
    decoded_frames: int | None = None
    clock_anchors: tuple[tuple[int, int], ...] = ()
    spans: tuple["CaptureTrack", ...] = ()
    ownership_windows: tuple[tuple[int | float, int | float | None], ...] | None = None
    # D52.2: session.json half-open gap ranges as stored; None (absent or not a
    # list) means unknown. Lists are not hashable, so the hash leaves them out.
    gaps: list | None = field(default=None, hash=False)
    # D-1220: the call's display name for a browser participant track, from a
    # session.json `labelSource: "dom"` label (untrusted page text, cleaned).
    participant_name: str | None = None
    dom_label: bool = False

    @property
    def pcm_rate(self):
        return track_source.OPUS_RATE if self.codec == "opus" else self.sample_rate

    @property
    def pcm_frames(self):
        return self.decoded_frames if self.codec == "opus" else self.frames

    @property
    def display_end_ms(self):
        # Keep source offsets untouched; only display positions are integer ms.
        if self.spans:
            return max((span.display_end_ms for span in self.spans), default=0)
        if self.clock_anchors:
            from .capture_clock import mapped_end_sample

            return (
                mapped_end_sample(
                    self.frames,
                    self.sample_rate,
                    self.start_offset_ms,
                    self.clock_anchors,
                    decoded_frames=self.decoded_frames if self.codec == "opus" else None,
                )
                * 1000
                // 48000
            )
        total = Fraction(str(self.start_offset_ms or 0)) + Fraction(self.frames * 1000, self.sample_rate)
        return total.numerator // total.denominator


@dataclass(frozen=True)
class LibrarySpeaker:
    id: str
    name: str
    provenance: str | None
    first_spoken_ms: int
    colour_index: int
    talk_ms: int = 0
    sample_span: tuple[int, int] | None = None
    stored_colour_index: int | None = None
    # D112 (L-86): meeting.json speakers[].background is true. The name, colour and
    # fallback number are kept; readers leave the speaker out of names, Search and exports.
    background: bool = False


@dataclass(frozen=True)
class PreviewTurn:
    speaker: str
    start_ms: int
    text: str
    row: object | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True, kw_only=True)
class Meeting(MeetingState):
    id: str
    directory: Path
    title: str
    started_at_ms: int | None
    duration_ms: int | None
    recorded_at_local: str | None = None
    # D112 (L-87): the start the person set in Set date and time (RFC 3339 with
    # its UTC offset), which started_at_ms already reflects; None otherwise.
    started_at_user: str | None = None
    created_at_ms: int | None = None
    speakers: tuple[LibrarySpeaker, ...] = ()
    words: tuple[portable.Word, ...] = ()
    # The validated file-order items before D24 speaker overlays.
    source_words: tuple | None = field(default=None, repr=False)
    payload_sha256: str | None = None
    local_summary: str = ""
    automatic_title: str | None = None
    preview_turns: tuple[PreviewTurn, ...] = ()
    turns: tuple = field(default=(), compare=False, repr=False)
    listening_turns: tuple = field(default=(), compare=False, repr=False)
    quote_line: str | None = None
    tracks: tuple[CaptureTrack, ...] = ()
    # One stored row per session.json track for R64 lanes, readable or not (library.track_rows).
    lane_rows: tuple[dict, ...] = field(default=(), compare=False, repr=False)
    capture_source: str | None = None
    capture_state: str | None = None
    capture_events: tuple[dict, ...] = ()
    # D58: readable session refusals, for the live Recording page lines.
    capture_refusals: tuple[dict, ...] = ()
    audio_file: Path | None = None
    published_file: Path | None = None
    published_key: tuple | None = None
    published_language: str | None = None
    published_missing: bool = False
    publication_notice: str | None = None
    recording_offset_minutes: int | None = None
    audio_size_bytes: int | None = None
    legacy_transcript_file: Path | None = None
    # L-57: the shown words are the file's own validated embedded transcript
    # (published or externally opened files, which have no legacy sidecar path).
    embedded_transcript: bool = False
    embedded_style: str | None = None
    # L-11 (D99 §2): an imported file that is plain audio, not a Zirmeto file yet.
    plain_audio: bool = False
    has_audio: bool = False
    metadata_editable: bool = True
    title_is_fallback: bool = False
    diagnostics: tuple[Diagnostic, ...] = ()
    metadata: dict = field(default_factory=dict, compare=False, repr=False)
    notes: tuple[dict, ...] = ()
    extensions: dict = field(default_factory=dict, compare=False, repr=False)
    # D63 #2: speaker id -> its own 16 kHz gap ranges (library.turn_gaps).
    turn_gaps: dict = field(default_factory=dict, compare=False, repr=False)
    # D121 (D-1411): the folder keeps a non-empty recognition cache or journal. Read by
    # the background scan, so the meeting page picks Resume without touching storage.
    recognition_cache_kept: bool = False

    collection_key: str | None = None

    @property
    def key(self):
        return self.collection_key or self.directory.name

    @property
    def display_start(self) -> int | str | None:
        # A local label stays naive; formatters never project it into a zone.
        return self.started_at_ms if self.started_at_ms is not None else self.recorded_at_local

    @property
    def sort_time(self):
        from .meeting_time import local

        if self.started_at_ms is not None:
            return self.started_at_ms
        wall = local(self.recorded_at_local)
        if wall is not None:
            # Ordering only. This is never exposed as a recording instant.
            return int(wall.replace(tzinfo=UTC).timestamp() * 1000)
        # R6.2/R6.3 (D112): createdAtUtc is never the meeting date, so an unknown
        # start sorts into the last group, "Date unknown", by title.
        return None

    @property
    def speaker_names(self):
        """R7.3: the names row and Library card leave background voices out (D112 / L-86)."""
        return tuple(s.name for s in self.speakers if not s.background)

    @property
    def background_speakers(self):
        """Visible (merged) speaker ids marked as background voices (D112 / L-86)."""
        return frozenset(s.id for s in self.speakers if s.background)

    def speaker_for(self, identifier):
        """Resolve a cached turn's speaker through merges, without repairing data."""
        from .speaker_merges import resolve_merges

        speakers = {speaker.id: speaker for speaker in self.speakers}
        entries = self.metadata.get("speakerMerges", [])
        known = set(speakers) | {identifier}
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict):
                    known.update(value for key in ("from", "into") if isinstance(value := entry.get(key), str))
        resolved = resolve_merges(entries, known).get(identifier, identifier)
        if resolved in speakers:
            return speakers[resolved]
        rank = len(speakers)
        return LibrarySpeaker(resolved, text("common.speaker.unnamed", n=rank + 1), "unnamed", 0, rank)

    @property
    def preview_speakers(self):
        """One chip per resolved speaker, including otherwise unlisted preview ids."""
        resolved = {}
        for identifier in [s.id for s in self.speakers] + [t.speaker for t in self.preview_turns]:
            speaker = self.speaker_for(identifier)
            resolved.setdefault(speaker.id, speaker)
        # D112 (L-86): background voices leave the names under the meeting title.
        return tuple(speaker for speaker in resolved.values() if not speaker.background)

    def row_texts(self):
        """R11 state-specific meta and second line; no capture labels become names."""
        if self.publication_notice and self.lifecycle == "saved":
            return ux_formats.row_meta(self.duration_ms, self.speaker_names), text(self.publication_notice)
        if self.lifecycle == "recording":
            state = meeting_sources(self)
            if self.capture_source in ("chromium", "chrome", "firefox", "browser", "browser-host") and (
                not self.capture_events or (state.others and state.source == "browser")
            ):
                return text("common.listeningInsideBrowser"), text("library.row.recording.line")
            return None, None
        if self.lifecycle == "saving":
            return None, None
        if self.transcript in ("queued", "running"):
            return None, text(
                "library.row.transcribing.line", duration=ux_formats.meeting_duration(self.duration_ms)
            ) if self.duration_ms is not None else None
        return ux_formats.row_meta(self.duration_ms, self.speaker_names), self.quote_line

    @property
    def transcribed_elsewhere(self):
        """L-57: an imported file arrived with its own validated, completed transcript.

        Only the trusted embedded reference counts; a transcript this computer wrote
        into the sidecar keeps the Imported provenance without the attribution.
        """
        return (
            self.origin == "received"
            and self.transcript == "done"
            and (self.legacy_transcript_file is not None or self.embedded_transcript)
        )

    @property
    def no_speech(self):
        return self.transcript == "done" and not self.words and self.has_audio and (self.duration_ms or 0) > 0

    @property
    def can_write_down(self):
        return (
            not self.published_missing
            and (super().can_write_down or self.lifecycle == "saved" and self.no_speech)
            and self.has_audio
            and self.metadata_editable
        )


@dataclass(frozen=True)
class LibraryGroup:
    title: str
    meetings: tuple[Meeting, ...]


@dataclass(frozen=True)
class LibrarySnapshot:
    meetings: tuple[Meeting, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()
    unavailable: bool = False
    directories: tuple[Path, ...] = ()

    def groups(self, *, now_ms, tz):
        result = []
        for meeting in self.meetings:
            title = ux_formats.day_group(meeting.display_start, now_ms=now_ms, tz=tz)
            if result and result[-1][0] == title:
                result[-1][1].append(meeting)
            else:
                result.append((title, [meeting]))
        return tuple(LibraryGroup(title, tuple(meetings)) for title, meetings in result)

    def as_dict(self, *, now_ms, tz):
        groups = []
        for group in self.groups(now_ms=now_ms, tz=tz):
            rows = []
            for meeting in group.meetings:
                elapsed = max(0, now_ms - meeting.started_at_ms) if meeting.started_at_ms is not None else 0
                badge = meeting.badge(live_ms=elapsed)
                rows.append(
                    dict(
                        id=meeting.id,
                        origin=meeting.origin,
                        lifecycle=meeting.lifecycle,
                        interruptedAtMs=meeting.interrupted_at_ms,
                        transcript=meeting.transcript,
                        etaMinutes=meeting.eta_minutes,
                        error=dict(id=meeting.error.id, action=meeting.error.action) if meeting.error else None,
                        badge=badge.text if badge else None,
                        title=meeting.title,
                        startMs=meeting.started_at_ms,
                        **(
                            {"recordedAtLocal": meeting.recorded_at_local}
                            if meeting.started_at_ms is None and meeting.recorded_at_local
                            else {}
                        ),
                        durationMs=meeting.duration_ms,
                        names=list(meeting.speaker_names),
                        quote=meeting.quote_line,
                        canWriteDown=meeting.can_write_down,
                        speakers=[dict(id=s.id, name=s.name, colourIndex=s.colour_index) for s in meeting.speakers],
                    )
                )
            groups.append(dict(title=group.title, meetings=rows))
        return dict(scan="failed" if self.unavailable else "ok" if self.meetings else "empty", groups=groups)


def _cache_kept(fd, name):
    """D121 (D-1411): a regular, non-empty recognition cache file; a link is never followed."""
    try:
        item = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except OSError:
        return False
    return stat.S_ISREG(item.st_mode) and item.st_size > 0


def _compacted_signature(fd, limit=256):
    """Stat keys of `tracks/*.opus`; a symlinked or unreadable tracks/ is keyed by itself."""
    try:
        item = os.stat(track_source.TRACKS, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return []
    result = [(track_source.TRACKS, item.st_mode, key(item))]
    if not stat.S_ISDIR(item.st_mode):
        return result
    try:
        folder = os.open(track_source.TRACKS, track_source.NOFOLLOW_DIRECTORY, dir_fd=fd)
    except OSError:
        return result
    try:
        for child in sorted(n for n in os.listdir(folder) if n.endswith(".opus"))[:limit]:
            try:
                info = os.stat(child, dir_fd=folder, follow_symlinks=False)
            except FileNotFoundError:
                continue
            result.append((f"{track_source.TRACKS}/{child}", info.st_mode, key(info)))
    finally:
        os.close(folder)
    return result


def _sort(meeting):
    unknown = meeting.sort_time is None
    return (
        unknown,
        -(meeting.sort_time or 0) if not unknown else 0,
        meeting.title.casefold() if unknown else "",
        meeting.title if unknown else "",
        meeting.id,
        meeting.key,
    )


_SHARED_LIMIT = 4
_shared_scanners = {}
_shared_lock = threading.Lock()


class LibraryScanner:
    """Reusable scanner with incremental rows and per-file stat-keyed caches.

    scan(changed_directories=...) updates only those direct children; None lists
    the root. One lock serializes scans/caches, including worker-thread callers.
    """

    def __init__(self, root=None, *, include_published=True):
        self.include_published = include_published
        self.root = library_root(root)
        self._lock = threading.RLock()
        self._files = FileCache()
        self._rows = {}
        self._row_cache = {}
        self._folder_diagnostics = {}
        self._directories = {}
        self._preview_cache = {}
        self._published_index = None

    @classmethod
    def for_meeting(cls, directory):
        """The process-wide scanner of the meeting's Library root.

        Background callers (queueing a write-down, live details, renames) share
        one scanner per root: its lock makes concurrent scans single-flight and
        its stat-keyed caches spare the next caller re-parsing and re-hashing
        every published Opus file (D-1215).
        """
        from .library_publication import root_for

        root = library_root(root_for(directory) or Path(directory).parent)
        try:
            resolved = root.resolve()
        except (OSError, RuntimeError):
            return cls(root)
        with _shared_lock:
            scanner = _shared_scanners.pop((resolved, cls), None)
            if scanner is None:
                scanner = cls(root)
            _shared_scanners[(resolved, cls)] = scanner  # most recently used last
            while len(_shared_scanners) > _SHARED_LIMIT:
                del _shared_scanners[next(iter(_shared_scanners))]
        return scanner

    def scan(self, *, capture_activity=None, changed_directories=None):
        with self._lock:
            return self._scan(capture_activity or {}, changed_directories)

    def _scan(self, activity, changed):
        activity = {str(k).lower(): v for k, v in activity.items()}
        diagnostics = []
        try:
            try:
                os.stat(self.root)
            except FileNotFoundError:
                try:
                    os.lstat(self.root)
                except FileNotFoundError:
                    for name in list(self._row_cache):
                        self._forget(name)
                    self._rows.clear()
                    self._directories.clear()
                    self._folder_diagnostics.clear()
                    self._files.entries.clear()
                    self._preview_cache.clear()
                    return LibrarySnapshot()
                raise OSError("dangling-root") from None
            resolved = self.root.resolve()
            root_fd = os.open(resolved, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except (OSError, RuntimeError):
            return LibrarySnapshot(diagnostics=(Diagnostic(self.root, "library-unreadable"),), unavailable=True)
        try:
            if changed is None:
                names = set(os.listdir(root_fd))
                for old in (
                    self._row_cache.keys() | self._folder_diagnostics.keys() | self._directories.keys()
                ) - names:
                    self._forget(old)
            else:
                names = {Path(p).name for p in changed}
            for name in sorted(names):
                directory = resolved / name
                identifier = meeting_id(directory)
                if identifier is None:
                    continue
                try:
                    info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
                except FileNotFoundError:
                    self._forget(name)
                    continue
                except Exception:
                    self._forget(name)
                    self._folder_diagnostics[name] = Diagnostic(directory, "meeting-unreadable")
                    meeting = _unreadable(directory, identifier, activity.get(identifier))
                    if meeting is not None:
                        self._rows[name] = meeting
                    continue
                if not stat.S_ISDIR(info.st_mode):
                    self._forget(name)
                    if stat.S_ISLNK(info.st_mode):
                        self._folder_diagnostics[name] = Diagnostic(directory, "unsafe-meeting-directory")
                    continue
                self._folder_diagnostics.pop(name, None)
                self._directories[name] = directory
                try:
                    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=root_fd)
                    try:
                        signature = []
                        cache_kept = False
                        for child in os.listdir(fd):
                            if child in ("session.json", "meeting.json", "transcript.json") or child.endswith(
                                (".opus", ".wav")
                            ):
                                try:
                                    item = os.stat(child, dir_fd=fd, follow_symlinks=False)
                                    signature.append((child, item.st_mode, key(item)))
                                except FileNotFoundError:
                                    continue
                            elif child == track_source.TRACKS:
                                signature.extend(_compacted_signature(fd))
                            elif child in _RECOGNITION_CACHE_NAMES and not cache_kept:
                                cache_kept = _cache_kept(fd, child)
                        # D121 (D-1411): only whether work is kept joins the fingerprint, so a
                        # growing journal during a job does not re-read the meeting on every scan.
                        fingerprint = (key(info)[:2], tuple(sorted(signature)), activity.get(identifier), cache_kept)
                        cached = self._row_cache.get(name)
                        if cached and cached[0] == fingerprint:
                            meeting = cached[1]
                        else:
                            meeting = self._read(
                                fd, directory, identifier, activity.get(identifier), [s[0] for s in signature]
                            )
                            if meeting is not None and cache_kept:
                                meeting = replace(meeting, recognition_cache_kept=True)
                            self._row_cache[name] = fingerprint, meeting
                    finally:
                        os.close(fd)
                except Exception:
                    self._row_cache.pop(name, None)
                    self._files.forget(directory)
                    self._preview_cache.pop(name, None)
                    meeting = _unreadable(directory, identifier, activity.get(identifier))
                if meeting is None:
                    self._rows.pop(name, None)
                else:
                    self._rows[name] = meeting
            diagnostics.extend(self._folder_diagnostics.values())
            snapshot = LibrarySnapshot(
                tuple(sorted(self._rows.values(), key=_sort)),
                tuple(diagnostics),
                directories=tuple(sorted(self._directories.values())),
            )
            if not self.include_published:
                return snapshot
            # Keep v1 folders readable while new recordings publish root files.
            from .library_v2_index import PublishedIndex

            if self._published_index is None:
                self._published_index = PublishedIndex(self)
            return self._published_index.combine(snapshot, activity)
        except OSError:
            return LibrarySnapshot(diagnostics=(Diagnostic(self.root, "library-unreadable"),), unavailable=True)
        finally:
            os.close(root_fd)

    def _forget(self, name):
        old = self._rows.pop(name, None) or self._row_cache.get(name, (None, None))[1]
        directory = old.directory if old else self._directories.get(name)
        if directory is not None:
            self._files.forget(directory)
        self._preview_cache.pop(name, None)
        self._row_cache.pop(name, None)
        self._folder_diagnostics.pop(name, None)
        self._directories.pop(name, None)

    def _load(self, fd, directory, name, kind, loader):
        return self._files.get(fd, directory / basename(name), kind, loader)

    def _load_span(self, fd, directory, parts, kind, loader):
        if len(parts) == 1:
            return self._load(fd, directory, parts[0], kind, loader)
        folder = os.open(basename(parts[0]), track_source.NOFOLLOW_DIRECTORY, dir_fd=fd)
        try:
            return self._files.get(folder, directory / parts[0] / basename(parts[1]), kind, loader)
        finally:
            os.close(folder)

    def _metadata(self, fd, directory, identifier, origin, diagnostics):
        try:
            raw = self._load(fd, directory, "meeting.json", "json", _json)
        except FileNotFoundError:
            return {}, {}, False
        except (OSError, ValueError):
            diagnostics.append(Diagnostic(directory / "meeting.json", "meeting-metadata-invalid"))
            return {}, {}, False
        if type(raw.get("version")) is int and raw["version"] > 1:
            diagnostics.append(Diagnostic(directory / "meeting.json", "unsupported-version"))
            return raw, {}, True
        speakers = raw.get("speakers", [])
        ids = [s.get("id") for s in speakers if isinstance(s, dict)] if isinstance(speakers, list) else []
        if (
            not valid(raw)
            or not isinstance(raw.get("id"), str)
            or raw["id"].lower() != identifier
            or len(ids) != len(set(ids))
            or (origin == "received") != isinstance(raw.get("received"), dict)
        ):
            diagnostics.append(Diagnostic(directory / "meeting.json", "meeting-metadata-invalid"))
            return {}, {}, False
        return raw, raw, False

    def _capture(self, fd, directory, identifier, names, diagnostics):
        salvaged = False
        capture = None
        try:
            capture = self._load(fd, directory, "session.json", "json", _json)
            if (
                type(capture.get("version")) is not int
                or capture["version"] != 1
                or not isinstance(capture.get("id"), str)
                or capture["id"].lower() != identifier
                or not isinstance(capture.get("tracks"), list)
                or len(capture["tracks"]) > 64
            ):
                raise ValueError("capture-identity-or-version")
            values = capture["tracks"]
        except (OSError, ValueError):
            # Compacted spans pair with their WAVs through a surviving
            # `sourceFile` record; without one, a WAV wins (S-12 §11).
            pairs = track_source.salvage_pairs(capture)
            capture, salvaged = {}, True
            values = track_source.salvage_values(
                [name for name in sorted(names) if name.startswith("track-") and name.endswith(".wav")],
                [
                    name
                    for name in sorted(names)
                    if name.startswith(track_source.TRACKS + "/") and name.endswith(".opus")
                ],
                pairs,
            )
            diagnostics.append(Diagnostic(directory / "session.json", "capture-recovered"))
        tracks = []
        lanes = []
        identifiers = [
            value.get("id") for value in values if isinstance(value, dict) and isinstance(value.get("id"), str)
        ]
        used = set(identifiers)
        files = set()
        for logical in values:
            start = len(tracks)
            physical = logical.get("spans") if isinstance(logical, dict) else None
            if physical is None:
                physical = [logical]
            elif not isinstance(physical, list) or not physical or len(physical) > 4096:
                diagnostics.append(Diagnostic(directory, "capture-track-unreadable"))
                lanes.append(_unplaced(logical))
                continue
            # Every span as read, or as session.json states it when it cannot be read (R64 lanes).
            stated = []
            for row in physical:
                value = dict(logical, **row) if isinstance(logical, dict) and isinstance(row, dict) else row
                if isinstance(value, dict) and isinstance(logical, dict) and logical.get("ended") is True:
                    value["ended"] = True
                try:
                    if not isinstance(value, dict):
                        raise ValueError("invalid-track")
                    span = track_source.describe(
                        value,
                        lambda parts, kind, loader: self._load_span(fd, directory, parts, kind, loader),
                        recovered=salvaged,
                    )
                    name, frames, rate, channels = span.relative, span.frames, span.sample_rate, span.channels
                    offset = _offset(value)
                    if offset is None:
                        diagnostics.append(Diagnostic(directory / name, "start-offset-unknown-display-zero"))
                    if name in files:
                        raise ValueError("duplicate-track-file")
                    files.add(name)
                    identity = value.get("id")
                    if not _valid_identity(identity) or identifiers.count(identity) != 1:
                        nonce = 0
                        identity = "recovered-" + str(uuid5(NAMESPACE_URL, name))
                        while identity in used:
                            nonce += 1
                            identity = "recovered-" + str(uuid5(NAMESPACE_URL, name + str(nonce)))
                        diagnostics.append(Diagnostic(directory / name, "track-identity-recovered"))
                    used.add(identity)
                    kind = _kind(value, name)
                    source_identity = value.get("sourceTrackId")
                    if source_identity is not None and not _valid_identity(source_identity):
                        source_identity = None
                        diagnostics.append(Diagnostic(directory / name, "source-track-identity-invalid"))
                    if kind in ("microphone", "local", "system"):
                        source_identity = None
                    tracks.append(
                        CaptureTrack(
                            directory / name,
                            frames,
                            rate,
                            offset,
                            value.get("ended"),
                            channels,
                            identity,
                            kind,
                            source_identity,
                            span.codec,
                            span.decoded_frames if span.codec == "opus" else None,
                            _anchors(value),
                            gaps=value.get("gaps") if isinstance(value.get("gaps"), list) else None,
                            participant_name=_participant_name(value, kind),
                            dom_label=value.get("labelSource") == "dom",
                        )
                    )
                    stated.append(tracks[-1])
                except (OSError, ValueError, TypeError):
                    diagnostics.append(Diagnostic(directory, "capture-track-unreadable"))
                    stated.append(_stated_span(value, identifiers))
            tracks[start:] = _logical_track(tracks[start:], logical)
            lanes.append(_lane_row(logical, tracks[start:], stated))
        return capture, tuple(tracks), tuple(row for row in lanes if row is not None), salvaged

    def _legacy_empty_import(self, fd, directory, names, metadata, embedded, cache):
        """Recover the reference dropped by older imports in memory only."""
        if not legacy_empty_candidate(metadata) or "transcript.json" in names:
            return metadata
        from .library_v2.xschema import embedded_style
        from .portable_context import empty_word_transcripts

        selected = embedded.default_transcript_id
        if embedded_style(embedded, selected, empty_result=True) is None or not empty_word_transcripts(embedded, cache):
            return metadata
        # Only the original, untouched copy with a successfully decoded empty default qualifies.
        name = metadata["received"]["originalName"]
        if cache.get(selected) != ():
            return metadata
        try:
            digest = self._load(
                fd, directory, name, "sha256", lambda stream, _info: hashlib.file_digest(stream, "sha256").hexdigest()
            )
        except (OSError, ValueError):
            return metadata
        if digest != metadata["received"]["sha256"]:
            return metadata
        reference = dict(kind="embedded", file=name, transcriptId=selected)
        return dict(metadata, transcript=dict(status="done", reference=reference))

    def _read(self, fd, directory, identifier, active, names):
        diagnostics = []
        origin = "received" if directory.name.startswith("Received-") else "own"
        raw, metadata, unsupported = self._metadata(fd, directory, identifier, origin, diagnostics)
        if origin == "received" and not metadata:
            return None
        capture, tracks, lanes, embedded, audio_file = {}, (), (), None, None
        embedded_words = {}
        audio_size = None
        duration, started, trusted = None, None, False
        lifecycle = active if origin == "own" and active in ("recording", "saving") else "saved"
        interrupted = None
        if origin == "own":
            capture, tracks, lanes, salvaged = self._capture(fd, directory, identifier, names, diagnostics)
            duration = max((t.display_end_ms for t in tracks), default=None)
            started = _date(capture.get("createdAt"))
            # D52.2: writers that record gap ranges flag long gaps in problemKind.
            # Older folders without ranges keep the any-gapFrames reading.
            gap = capture.get("problemKind") == "gap" or any(
                isinstance(t, dict) and t.get("gaps") is None and _integer(t.get("gapFrames")) and t["gapFrames"] > 0
                for t in capture.get("tracks", [])
            )
            from .writer_loss import writer_only

            if (
                salvaged
                # D69.2: writer-only loss is shown as a normal recording (no badge).
                or capture.get("state") == "interrupted"
                and not writer_only(capture)
                or capture.get("state") == "recording"
                and lifecycle == "saved"
                or gap
            ):
                interrupted = duration
        else:
            received = metadata["received"]
            started = None
            try:
                name = basename(received["originalName"])
                audio_file = directory / name
                embedded, duration, trusted, embedded_words, audio_size = self._load(fd, directory, name, "opus", _opus)
                if trusted and embedded.is_readable:
                    raw = metadata = self._legacy_empty_import(fd, directory, names, metadata, embedded, embedded_words)
                # R6.2 (D112): an import-time prefix means the file had no start; its DATE is not one.
                started = None if import_time(metadata) else embedded.recorded_at_ms
            except (OSError, ValueError):
                diagnostics.append(Diagnostic(directory, "received-audio-unreadable"))
        recorded_at_local = embedded.recorded_at_local if embedded and not import_time(metadata) else None
        started_at_user = user_start(metadata)
        if started_at_user is not None:
            # R6.2 (D112): a date the person set wins over every other start.
            started, recorded_at_local = milliseconds(started_at_user), None
        words, payload_sha256, transcript, eta, error = self._transcript(
            fd, directory, metadata, origin, embedded, trusted, embedded_words, diagnostics
        )
        from .speaker_merges import apply_merges

        known = [s["id"] for s in metadata.get("speakers", [])]
        if embedded:
            known.extend(s.id for s in embedded.speakers)
        gaps = turn_gaps(
            tracks,
            metadata,
            embedded.manifest.get("x") if embedded and embedded.manifest else None,
            [*known, *(word.speaker for word in words)],
            lanes,
        )
        if transcript in ("queued", "running"):
            # D56: this attempt's silent tracks, which take no R64 lane, reach meeting.json only
            # when it is done; until then its words get no gap breaks rather than another lane's.
            gaps = {}
        raw_words = words
        words = apply_merges(words, metadata.get("speakerMerges", []), known)
        received_name = metadata.get("received", {}).get("originalName") if origin == "received" else None
        title_values = [
            metadata.get("title"),
            capture.get("title"),
            embedded.manifest["meeting"].get("title") if embedded and embedded.manifest else None,
            embedded.tags.get("TITLE") if embedded else None,
            Path(received_name).stem if received_name else None,
        ]
        title = next((t.strip() for t in title_values if isinstance(t, str) and t.strip()), None)
        reference = (metadata.get("transcript") or {}).get("reference") or {}
        style = None
        if embedded and trusted and reference.get("kind") == "embedded" and (transcript == "done" or words):
            from .portable_context import embedded_result

            selected = reference.get("transcriptId", embedded.default_transcript_id)
            result, style = embedded_result(embedded, selected, embedded_words)
            if transcript == "done":
                transcript = result
        legacy_transcript_file = (
            audio_file
            if (
                origin == "received"
                and (bool(words) or style is not None)
                and transcript in ("done", "queued", "running")
                and embedded is not None
                and embedded.is_readable
                and reference.get("kind") == "embedded"
                and reference.get("transcriptId", embedded.default_transcript_id) == embedded.default_transcript_id
            )
            else None
        )
        from .source_ownership import windows

        events = read_events(capture.get("events")) if origin == "own" else ()
        placed = []
        for track in tracks:
            ownership = windows(track.kind, events)
            # Each placed span sounds only inside its windows; an unplaced one is never clipped at a guessed zero.
            spans = tuple(
                replace(span, ownership_windows=ownership) if span.start_offset_ms is not None else span
                for span in track.spans
            )
            if ownership is not None and track.start_offset_ms is None:
                diagnostics.append(Diagnostic(track.path, "ownership-start-offset-unknown"))
                track = replace(track, spans=spans)
            else:
                track = replace(track, ownership_windows=ownership, spans=spans)
            placed.append(track)
        tracks = tuple(placed)
        speakers = _speakers(
            words,
            metadata.get("speakers", []),
            embedded if origin == "received" else None,
            raw_words=raw_words,
        )
        from .summary_service import projection

        automatic = next((v.strip() for v in title_values[1:-1] if isinstance(v, str) and v.strip()), None)
        markdown = projection(metadata, words, speakers, transcript, embedded)
        speaker_names = {speaker.id: speaker.name for speaker in speakers}
        return Meeting(
            id=identifier,
            directory=directory,
            lifecycle=lifecycle,
            origin=origin,
            interrupted_at_ms=interrupted,
            transcript=transcript,
            eta_minutes=eta,
            error=error,
            automatic_title=automatic,
            title=title or text("library.untitled"),
            local_summary=markdown,
            title_is_fallback=title is None,
            started_at_ms=started,
            recorded_at_local=recorded_at_local,
            started_at_user=started_at_user,
            created_at_ms=_date(embedded.created_at) if embedded else None,
            duration_ms=duration,
            words=tuple(words),
            source_words=raw_words,
            payload_sha256=payload_sha256,
            preview_turns=self._preview(directory.name, words, gaps, speaker_names),
            turns=self._preview_cache.get(directory.name, (None, None, ()))[2],
            listening_turns=self._preview_cache[directory.name][4] if words else (),
            turn_gaps=gaps,
            speakers=speakers,
            quote_line=_quote(
                words,
                metadata.get("quoteOverride"),
                self._preview_cache.get(directory.name, (None, None, ()))[2],
                speaker_name=lambda speaker: speaker_names.get(speaker, speaker),
            )
            if transcript in ("done", "queued", "running")
            else None,
            tracks=tracks,
            lane_rows=lanes,
            capture_source=capture.get("source") if origin == "own" else None,
            capture_state=capture.get("state") if origin == "own" else None,
            capture_events=events,
            capture_refusals=tuple(read_refusals(capture.get("refusals"))) if origin == "own" else (),
            recording_offset_minutes=(
                capture["startedAtUtcOffsetMinutes"]
                if type(capture.get("startedAtUtcOffsetMinutes")) is int
                and -720 <= capture["startedAtUtcOffsetMinutes"] <= 840
                else None
            ),
            audio_file=audio_file,
            audio_size_bytes=audio_size,
            plain_audio=origin == "received" and embedded is not None and embedded.state == portable.State.PLAIN_AUDIO,
            legacy_transcript_file=legacy_transcript_file,
            embedded_style=style,
            has_audio=bool(tracks) if origin == "own" else duration is not None,
            metadata_editable=not unsupported,
            diagnostics=tuple(diagnostics),
            metadata=raw,
            notes=tuple(metadata.get("notes", [])),
            extensions=embedded.manifest.get("x", {})
            if embedded and embedded.manifest and isinstance(embedded.manifest.get("x"), dict)
            else {},
        )

    def _preview(self, name, words, gaps=None, speaker_names=None):
        if not words:
            self._preview_cache.pop(name, None)
            return ()
        cached = self._preview_cache.get(name)
        if cached is not None and cached[0] is words and cached[3] == gaps:
            rows, listening = cached[2], cached[4]
        else:
            # Group once on the scanner worker; metadata changes reuse rows.
            rows, listening = reading_turns(words, gaps=gaps), speaker_turns(words)
        names = speaker_names or {}
        labels = tuple(
            (aside.speaker, names.get(aside.speaker, aside.speaker)) for row in rows[:3] for _after, aside in row.asides
        )
        if cached is not None and cached[2] is rows and cached[5] == labels:
            return cached[1]
        result = tuple(
            PreviewTurn(t.speaker, t.start_ms, row_text(t, lambda speaker: names.get(speaker, speaker))[0], t)
            for t in rows[:3]
        )
        self._preview_cache[name] = words, result, rows, gaps, listening, labels
        return result

    def _transcript(self, fd, directory, metadata, origin, embedded, trusted, embedded_words, diagnostics):
        value = metadata.get("transcript")
        status = value["status"] if value else None
        reference = (
            value["reference"] if value else dict(kind="sidecar", file="transcript.json", format=portable.WORDS_FORMAT)
        )
        stored = metadata.get("error")
        error = MeetingError(stored["id"], stored["action"]) if stored else None
        words, readable, present = (), False, False
        payload_sha256 = None
        try:
            # D67.2, D67.8a: a failed or none meeting shows the words it references, as
            # stored (D47); hiding is a writer-side choice (on failure it stores null).
            if reference is not None and status != "damaged":
                if (
                    origin == "received"
                    and not trusted
                    and (
                        reference["kind"] != "sidecar"
                        or embedded is None
                        or embedded.state == portable.State.UNKNOWN_FORMAT
                        or embedded.is_readable
                    )
                ):
                    raise ValueError("received-body-untrusted")
                if reference["kind"] == "sidecar":

                    def load_words(stream, info):
                        data = stream.read(portable.INFLATE_CEILING + 1)
                        if len(data) > portable.INFLATE_CEILING:
                            raise ValueError("metadata-too-large")
                        body = strict_json(data)
                        if not isinstance(body, dict):
                            raise ValueError("metadata-not-object")
                        return _sidecar_words(body), hashlib.sha256(data).hexdigest()

                    words, payload_sha256 = self._load(fd, directory, "transcript.json", "words", load_words)
                else:
                    if (
                        origin != "received"
                        or reference["file"] != metadata["received"]["originalName"]
                        or embedded is None
                    ):
                        raise ValueError("embedded-reference-mismatch")
                    selected = reference.get("transcriptId", embedded.default_transcript_id)
                    if selected not in embedded_words:
                        try:
                            embedded_words[selected] = tuple(portable.load_words(embedded, selected))
                        except ValueError:
                            embedded_words[selected] = None
                    payload_sha256 = portable.transcript_digest(embedded, selected)
                    words = embedded_words[selected]
                    if words is None:
                        raise ValueError("embedded-transcript-unreadable")
                readable, present = True, True
        except FileNotFoundError:
            present = status is not None
        except (OSError, ValueError, KeyError, TypeError):
            present = True
            diagnostics.append(Diagnostic(directory, "transcript-unreadable"))
        if status in ("queued", "running"):
            eta = metadata.get("etaMinutes")
            return words, payload_sha256, status, eta if _integer(eta) else None, error
        if status == "failed":
            return words, payload_sha256, "failed", None, error or MeetingError("transcribe-failed", "Try again")
        if status == "damaged" or status == "done" and not readable or status is None and present and not readable:
            actionable = error if error and error.action is not None else MeetingError("transcript-damaged", None)
            return (), None, "damaged", None, actionable
        if status is None:
            status = "done" if readable else "none"
        return words, payload_sha256, status, None, error


def _unreadable(directory, identifier, activity):
    if directory.name.startswith("Received-"):
        return None
    return Meeting(
        id=identifier,
        directory=directory,
        title=text("library.untitled"),
        title_is_fallback=True,
        started_at_ms=None,
        duration_ms=None,
        lifecycle=activity if activity in ("recording", "saving") else "saved",
        diagnostics=(Diagnostic(directory, "meeting-unreadable"),),
    )


def _sidecar_words(body):
    if "items" in body and body["items"] is None:
        return ()
    items = body.get("items")
    if not isinstance(items, list):
        raise ValueError("invalid-transcript-items")
    words = []
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("speaker"), str)
            or not item["speaker"]
            or not isinstance(item.get("text"), str)
        ):
            raise ValueError("invalid-transcript-word")
        start, end = item.get("startMs"), item.get("endMs")
        if not _integer(start) or not _integer(end) or end < start:
            raise ValueError("invalid-transcript-time")
        words.append(portable.Word(item["speaker"], start, end, item["text"], item.get("lowConfidenceSpeaker") is True))
    return tuple(words)


def track_rows(tracks, extensions, lanes=()):
    """Every track the folder or file lists, as stored rows, and the file's own D56 silent ids.

    The R64 lanes of the write-down and of the gap map (source_ownership.speaker_lanes)
    read these same rows. `lanes` are the scanner's, one per session.json track:
    placed as read, or as session.json states it when this reader cannot read it,
    so a file that goes missing moves no lane. A scanned track without one (a
    Meeting built elsewhere) is placed as read. The file's x["codemyriad.io"].tracks
    then only reserve their ids; without session tracks they are the rows, and
    the file's own silent list applies.
    """
    from .transcription import recorded_silent_tracks

    silent = frozenset()
    ours = extensions.get("codemyriad.io") if isinstance(extensions, dict) else None
    stored = ours.get("tracks") if isinstance(ours, dict) else None
    stored = [track for track in stored if isinstance(track, dict)] if isinstance(stored, list) else []
    rows = [row for row in lanes if isinstance(row, dict)] if isinstance(lanes, (list, tuple)) else []
    # An id that is not text names no scanned track; the row still reserves its source id.
    named = {row.get("id") for row in rows if isinstance(row.get("id"), str)}
    rows += [_track_row(track) for track in tracks if track_identity(track) not in named]
    if rows:
        stored = [_unplaced(track) for track in stored]
    else:
        stored = [_stored_row(track) for track in stored]
        stored_meeting = ours.get("meeting") if isinstance(ours, dict) else None
        if isinstance(stored_meeting, dict):
            silent = recorded_silent_tracks(stored_meeting)
    return [*rows, *stored], silent


def turn_gaps(tracks, metadata, extensions, known=(), lanes=()):
    """D63 #2: each speaker's own gap ranges, which turns never span (presentation, D47).

    From the session.json tracks when the folder has them, else from the file's
    x["codemyriad.io"].tracks, whose D56 silent tracks the file's own
    x["codemyriad.io"].meeting lists. A file without `gaps` gives no ranges, so
    no breaks. `known` lists the speaker ids its speakerMerges resolve against.
    `lanes` are the scanner's Meeting.lane_rows. A track session.json lists
    but this reader cannot read keeps its lane and its stored gaps; an x track or
    a row this reader cannot place gives no ranges but keeps its speaker's empty
    entry, so it never takes another source's ranges as a voice. The rows are
    track_rows', so the lanes are the write-down's.
    """
    from .source_ownership import speaker_gap_ranges
    from .speaker_merges import resolve_merges
    from .transcription import recorded_silent_tracks

    merges = resolve_merges(metadata.get("speakerMerges", []), known)
    silent = recorded_silent_tracks(metadata)
    try:
        rows, stored_silent = track_rows(tracks, extensions, lanes)
        return speaker_gap_ranges(rows, silent=silent | stored_silent, merges=merges, speakers=known)
    except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
        # Rows are checked one at a time (source_ownership._placeable); this only keeps the meeting.
        return {}


def track_identity(track):
    """A scanned track's capture id; a recovered model without one is named by its file."""
    return track.id or "recovered-" + str(uuid5(NAMESPACE_URL, track.path.name))


def _track_row(track):
    def placed(value):
        return dict(
            startOffsetMs=value.start_offset_ms,
            sampleRate=value.sample_rate,
            frames=value.frames,
            **({"clockAnchors": [list(point) for point in value.clock_anchors]} if value.clock_anchors else {}),
        )

    identity = track_identity(track)
    row = dict(placed(track), id=identity, kind=track.kind, sourceTrackId=track.source_track_id, gaps=track.gaps)
    if track.spans:
        row["spans"] = [placed(span) for span in track.spans]
    return row


def _unplaced(track):
    # No frames: source_ownership._placeable refuses it, so only its speaker's entry is kept.
    return dict(track, frames=None)


def _stored_row(track):
    # x tracks keep their offsets on the spans; the logical start is the earliest, unknown if any is.
    # A row this reader cannot read is unplaced, and costs only its own breaks.
    if not isinstance(track.get("id"), str):
        return _unplaced(track)
    spans = track.get("spans") or ()
    spans = [span for span in spans if isinstance(span, dict)] if isinstance(spans, (list, tuple)) else None
    offsets = [span.get("startOffsetMs") for span in spans or ()]
    frames = [span.get("frames") or 0 for span in spans or ()]
    if (
        spans is None
        or not all(type(value) in (int, float) for value in offsets if value is not None)
        or not all(type(value) is int for value in frames)
    ):
        return _unplaced(track)
    # As the scanner reads session.json: an empty span without an offset has no place.
    rows = list(zip(spans, offsets, frames, strict=True))
    rows = [(span, at, count) for span, at, count in rows if count or at is not None] or rows[:1]
    offsets = [at for _span, at, _count in rows]
    return dict(
        track,
        spans=[span for span, _at, _count in rows],
        startOffsetMs=min(offsets) if offsets and None not in offsets else None,
        frames=sum(count for _span, _at, count in rows),
    )


def _valid_identity(value):
    return isinstance(value, str) and 0 < len(value.encode()) <= 200


def _offset(value):
    offset = value.get("startOffsetMs")
    if type(offset) not in (int, float) or not 0 <= offset <= 86400000 or not math.isfinite(offset):
        return None
    return offset


def _kind(value, name):
    kind = value.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        kind = {"track-microphone.wav": "microphone", "track-system.wav": "system"}.get(name, "unknown")
    return kind


def _participant_name(value, kind):
    """D-1220: a browser track's `dom` label (the participant name the call showed), or None.

    Only `labelSource: "dom"` labels name a person; browser labels are track ids
    and device labels are the recorder's own Me/The others.
    """
    label = value.get("label")
    if value.get("labelSource") != "dom" or kind in ("microphone", "local", "system") or not isinstance(label, str):
        return None
    return " ".join(label_text(" ".join(label[:4096].split())).split())[:200] or None


def _anchors(value):
    anchors = value.get("clockAnchors", ())
    if not isinstance(anchors, (list, tuple)):
        return ()
    return tuple(
        tuple(point)
        for point in anchors
        if isinstance(point, list)
        and len(point) == 2
        and all(type(part) is int and 0 <= part <= 2**63 for part in point)
    )


def _logical_track(spans, logical):
    """One session.json track from its scanned spans, as a list of at most one."""
    # An empty span without an offset has no audio and no place, so it cannot unplace its siblings.
    kept = [span for span in spans if span.frames or span.start_offset_ms is not None] or spans[:1]
    if len(kept) < 2:
        return kept
    offset = min((span.start_offset_ms for span in kept if span.start_offset_ms is not None), default=0)
    if any(span.start_offset_ms is None for span in kept):
        offset = None
    return [
        replace(
            kept[0],
            frames=sum(span.frames for span in kept),
            start_offset_ms=offset,
            codec="pcm",
            decoded_frames=None,
            clock_anchors=(),
            ended=logical.get("ended"),
            spans=tuple(kept),
            dom_label=any(span.dom_label for span in kept),
            participant_name=next((span.participant_name for span in kept if span.participant_name), None),
            gaps=logical.get("gaps") if isinstance(logical.get("gaps"), list) else None,
        )
    ]


def _stated_span(value, identifiers):
    """A span this reader cannot read, placed as session.json states it; None when it cannot be."""
    if not isinstance(value, dict):
        return None
    rate, frames, identity = value.get("sampleRate"), value.get("frames"), value.get("id")
    if type(rate) is not int or rate < 1 or type(frames) is not int or frames < 0:
        return None
    name = value.get("file") if isinstance(value.get("file"), str) else ""
    kind = _kind(value, name)
    source = value.get("sourceTrackId")
    # session.json strings always encode (recording_session.strict_json).
    identity = identity if _valid_identity(identity) and identifiers.count(identity) == 1 else None
    source = source if _valid_identity(source) and kind not in ("microphone", "local", "system") else None
    return CaptureTrack(
        Path(name),
        frames,
        rate,
        _offset(value),
        value.get("ended"),
        id=identity,
        kind=kind,
        source_track_id=source,
        clock_anchors=_anchors(value),
        gaps=value.get("gaps") if isinstance(value.get("gaps"), list) else None,
    )


def _lane_row(logical, read, stated):
    """One session.json track's R64 row: placed as read, or as it states where a span cannot be read."""
    if not isinstance(logical, dict):
        return None
    if None not in stated and (placed := _logical_track(stated, logical)):
        track = placed[0]
        if read:
            # The scanner's identity, which a span it could not read never recovers.
            track = replace(track, id=read[0].id, kind=read[0].kind, source_track_id=read[0].source_track_id)
        if track.id is not None:
            return _track_row(track)
    return _track_row(read[0]) if read else _unplaced(logical)


def _speakers(words, values, embedded, *, stored_labels=False, raw_words=None):
    from .speaker_merges import speaker_metrics

    metrics = speaker_metrics(words)
    metadata = {s["id"]: s for s in values}
    labels = {s.id: s.label for s in embedded.speakers} if embedded else {}
    raw_rank = None
    if raw_words is not None:
        raw_first = {}
        for index, word in enumerate(raw_words):
            raw_first[word.speaker] = min(raw_first.get(word.speaker, (word.start_ms, index)), (word.start_ms, index))
        raw_rank = {identifier: index for index, identifier in enumerate(sorted(raw_first, key=raw_first.get))}
    first = {}
    for index, word in enumerate(words):
        first[word.speaker] = min(first.get(word.speaker, (word.start_ms, index)), (word.start_ms, index))
    result = []
    for rank, identifier in enumerate(sorted(first, key=first.get)):
        value = metadata.get(identifier, {})
        name = labels.get(identifier) if stored_labels else value.get("name")
        if name is None:
            label = labels.get(identifier) if value.get("provenance") != "unnamed" else None
            name = (
                label
                if label and not re.fullmatch(r"Speaker \d+", label)
                else text("common.speaker.unnamed", n=rank + 1)
            )
        stored = value.get("colourIndex")
        stored_colour = (
            stored
            if type(stored) is int and stored >= 0
            else (raw_rank.get(identifier) if raw_rank is not None else None)
        )
        result.append(
            LibrarySpeaker(
                identifier,
                name,
                value.get("provenance"),
                first[identifier][0],
                rank,
                metrics[identifier]["talkMs"],
                metrics[identifier]["sample"],
                stored_colour,
                value.get("background") is True,
            )
        )
    return tuple(result)


def _quote(words, override, rows=None, *, speaker_name=lambda speaker: speaker):
    if not words:
        return None
    if isinstance(override, dict):
        text = " ".join(override["text"].split())
        if len(text) >= 2 and (text[0], text[-1]) in (("“", "”"), ('"', '"'), ("‘", "’"), ("'", "'")):
            text = text[1:-1].strip()
        if text:
            return f"“{text}”"
    rows = reading_turns(words) if rows is None else rows
    candidates = [row for row in rows if row.start_ms < 600000]
    if not candidates:
        return None
    chosen = min(candidates, key=lambda row: (-(row.end_ms - row.start_ms), row.start_ms, row.first_word))
    shown = row_text(chosen, speaker_name)[0]
    return f"“{shown}”" if shown else None


def scan_library(root=None, *, capture_activity=None):
    return LibraryScanner(root).scan(capture_activity=capture_activity)


class LibraryCollectionScanner:
    """Read the primary Library plus exactly its durable pending folders."""

    def __init__(self):
        self.scanners = {}

    @property
    def root(self):
        return library_root()

    @property
    def roots(self):
        from .library_location import roots

        return roots()

    def scan(self, *, capture_activity=None, changed_directories=None):
        import hashlib
        from dataclasses import replace

        from .library_location import load, roots

        value = load()
        current_roots = roots(value)
        pending = {Path(e["source"]).resolve() for e in value["pending"]}
        pairs = [entry for entry in value["pending"] if entry.get("pair")]
        meetings, diagnostics, directories, seen = [], [], [], set()
        unavailable = False
        for root in current_roots:
            scanner = self.scanners.setdefault(root, LibraryScanner(root))
            changed = (
                None
                if changed_directories is None
                else {p for p in changed_directories if Path(p).parent == root.resolve()}
            )
            snapshot = scanner.scan(capture_activity=capture_activity, changed_directories=changed)
            unavailable |= snapshot.unavailable and root == current_roots[0]
            diagnostics.extend(snapshot.diagnostics)
            for meeting in snapshot.meetings:
                directory = meeting.directory.resolve()
                skip = False
                for entry in pairs:
                    phase = entry["pair"]["phase"]
                    if directory == Path(entry["source"]).resolve() and phase in ("published", "retired"):
                        skip = True
                    if directory == Path(entry["target"]).resolve() and phase == "staged":
                        from .library_publication import root_for

                        stage = root_for(directory) / (MOVING + entry["pair"]["op"])
                        if not (stage / "audio.opus").exists():
                            skip = True  # Our partial destination is not yet authoritative.
                if skip:
                    continue
                if root != current_roots[0] and meeting.directory.resolve() not in pending:
                    continue
                if meeting.key in seen:
                    meeting = replace(
                        meeting, collection_key=meeting.key + "@" + hashlib.sha256(str(root).encode()).hexdigest()[:16]
                    )
                seen.add(meeting.key)
                meetings.append(meeting)
            directories.extend(snapshot.directories)
        for root in self.scanners.keys() - set(current_roots):
            del self.scanners[root]
        return LibrarySnapshot(tuple(sorted(meetings, key=_sort)), tuple(diagnostics), unavailable, tuple(directories))
