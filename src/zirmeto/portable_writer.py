# SPDX-License-Identifier: GPL-3.0-or-later
"""Zirmeto descriptors and a streaming OpusTags rewrite; no audio is re-encoded."""

import base64
import gzip
import hashlib
import json
import struct
from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone

from . import portable
from .export_audio import check_cancel
from .library_v2 import xschema
from .meeting_time import absolute, utc, wall_clock
from .transcript import normalize_quote_items

ENCODING = "base64url+gzip+utf8json"
MANIFEST_MIME = "application/vnd.cassini.portable-meeting+json"
WORDS_MIME = "application/vnd.cassini.transcript-words+json"
SCHEMA = "https://format.gocassini.com/schema/cassini-portable-meeting-manifest-v1.schema.json"
HINT = (
    "Concatenate CASSINI_PAYLOAD_000..N for the manifest; for a transcript body concatenate "
    "CASSINI_TX_<ID>_PAYLOAD_000..N. Each chunk set: base64url decode, gzip decompress, parse UTF-8 JSON."
)


def chunk_set(prefix, value, mime):
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) > portable.INFLATE_CEILING:
        raise ValueError("Exported metadata exceeds the portable format limit")
    gz = gzip.compress(raw, mtime=0)
    encoded = base64.urlsafe_b64encode(gz).rstrip(b"=").decode()
    chunks = [encoded[i : i + 4096] for i in range(0, len(encoded), 4096)]
    if len(chunks) > portable.MAX_CHUNKS:
        raise ValueError("Exported metadata exceeds the portable chunk limit")
    ref = dict(
        prefix=prefix,
        chunkCount=len(chunks),
        sha256=hashlib.sha256(raw).hexdigest(),
        rawBytes=len(raw),
        gzipBytes=len(gz),
        mime=mime,
        encoding=ENCODING,
    )
    tags = {
        prefix + key: str(value)
        for key, value in dict(
            MIME=mime,
            ENCODING=ENCODING,
            CHUNK_COUNT=len(chunks),
            SHA256=ref["sha256"],
            RAW_BYTES=len(raw),
            GZIP_BYTES=len(gz),
        ).items()
    }
    tags.update({f"{prefix}{i:03d}": chunk for i, chunk in enumerate(chunks)})
    return tags, ref


def recording_date(value):
    """Only an absolute DATE with an explicit, known offset is capture time."""
    instant = absolute(value)
    return instant.isoformat() if instant else None


def _has_exportable_words(meeting, *, preserve_stored_transcript=False):
    if meeting.transcript == "damaged" or not meeting.words:
        return False
    if meeting.transcript == "done":
        return True
    if getattr(meeting, "published_file", None) is not None:
        return True
    if all(getattr(word, "text_is_stored", False) for word in meeting.words):
        return True
    if preserve_stored_transcript:
        transcript = (meeting.metadata or {}).get("transcript")
        return isinstance(transcript, dict) and transcript.get("reference") is not None
    return False


def descriptors(
    meeting,
    digest,
    *,
    policy=None,
    tz=None,
    recorded_at_local=None,
    recorded_date=None,
    allow_recording_start=True,
    preserve_stored_transcript=False,
):
    export_words = _has_exportable_words(meeting, preserve_stored_transcript=preserve_stored_transcript)
    stored = bool(meeting.words) and all(getattr(word, "text_is_stored", False) for word in meeting.words)
    ordered = meeting.words
    if not stored and export_words:
        ordered = sorted(meeting.words, key=lambda word: word.start_ms)
    items = (
        [
            dict(
                speaker=w.speaker,
                startMs=w.start_ms,
                endMs=w.end_ms,
                text=w.text,
                **({"lowConfidenceSpeaker": True} if w.low_confidence else {}),
            )
            for w in ordered
        ]
        if export_words
        else []
    )
    if not stored:
        items = normalize_quote_items(items)
    body = dict(format=portable.WORDS_FORMAT, wordCount=len(items), items=items)
    exported = {item["speaker"] for item in items}
    words_tags, reference = chunk_set("CASSINI_TX_WORDS_PAYLOAD_", body, WORDS_MIME)
    shape = dict(
        sampleRate=48000,
        channels=digest["channels"],
        sampleCount=digest["sampleCount"],
        durationMs=digest["durationMs"],
    )
    date = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    capture_date = recording_date(recorded_date)
    started = None
    capture_date = utc(capture_date)
    if capture_date is None and allow_recording_start and meeting.origin == "own" and meeting.started_at_ms is not None:
        instant = datetime.fromtimestamp(meeting.started_at_ms / 1000, UTC)
        capture_date = utc(instant.isoformat())
        offset = meeting.recording_offset_minutes
        if type(offset) is int and -720 <= offset <= 840:
            started = instant.astimezone(timezone(timedelta(minutes=offset)))
    identifier = "mtg_" + digest["sha256"]
    manifest = dict(
        kind="cassini-portable-meeting",
        version=1,
        profile="ogg-opus",
        meeting=dict(id=identifier, title=meeting.title, createdAtUtc=date, durationMs=shape["durationMs"]),
        audio=dict(container="ogg", codec="opus", **shape),
        integrity=dict(matchPolicy="exact-opus-audio-v1", opusAudioSha256=digest["sha256"], **shape),
        # D65: speakers listed are only those in the exported words.
        speakers=[dict(id=s.id, label=s.name) for s in meeting.speakers if s.id in exported],
        transcripts=[
            dict(id="words", default=True, format=portable.WORDS_FORMAT, wordCount=len(items), payloadRef=reference)
        ],
    )
    if capture_date is not None:
        manifest["meeting"]["recordedAtUtc"] = capture_date
    if items and all(word.ends_bounded_by_audio for word in meeting.words):
        manifest["provenance"] = {"wordTimings": {"endsBoundedByAudio": True}}
    user = getattr(meeting, "started_at_user", None)
    if absolute(user) is not None:
        # D112 (L-87): a date the person set travels as the start: DATE and
        # meeting.startedAt with their offset, recordedAtLocal its wall clock.
        manifest["meeting"].update(startedAt=user, recordedAtUtc=utc(user), recordedAtLocal=wall_clock(user))
    elif recorded_at_local is not None:
        # A Received row's Library date may be artifact/export/import time.
        # Carry only an explicitly stored recording wall-clock label forward.
        try:
            parsed = datetime.strptime(recorded_at_local, "%Y-%m-%dT%H:%M:%S")
        except (TypeError, ValueError):
            pass
        else:
            if parsed.strftime("%Y-%m-%dT%H:%M:%S") == recorded_at_local:
                manifest["meeting"]["recordedAtLocal"] = recorded_at_local
    elif started is not None:
        manifest["meeting"]["recordedAtLocal"] = started.strftime("%Y-%m-%dT%H:%M:%S")
    if policy is not None:
        manifest["audioEncode"] = deepcopy(policy)
    extension = deepcopy(meeting.extensions)
    # A share is a new, resolved transcript, not the Library's original-ID
    # document. Do not export our understood UUID ownership/Undo history
    # without the original words it describes. Foreign/future x stays opaque.
    ours = extension.get("codemyriad.io")
    if isinstance(ours, dict) and ours.get("schema") == 1 and xschema.valid(ours):
        extension.pop("codemyriad.io")
    xschema.sync_notes(extension, meeting.notes)
    domain = extension.get(xschema.NOTES_DOMAIN, {})
    # D19: only a track with samples is placed at an assumed 0 (Mac's MeetingFileExporter, finalize).
    if meeting.origin == "own" and any(t.start_offset_ms is None and t.frames != 0 for t in meeting.tracks):
        if not isinstance(domain, dict):
            raise ValueError("Invalid shared recovery metadata")
        recovery = domain.get("recovery")
        recovery = recovery if isinstance(recovery, dict) else {}
        recovery["offsetsAssumedZero"] = True
        domain["recovery"] = recovery
    if isinstance(domain, dict):
        style = xschema.selected_style(meeting) if export_words or meeting.transcript == "done" else None
        xschema.resolved_share_styles(domain, reference["sha256"], style)
        if domain:
            extension[xschema.NOTES_DOMAIN] = domain
        else:
            extension.pop(xschema.NOTES_DOMAIN, None)
    if extension:
        manifest["x"] = extension
    return file_tags(manifest, words_tags), manifest


def file_tags(manifest, words_tags, *, date_fallback=True):
    """Every tag of a file with one default `words` transcript, mirroring `manifest`.

    Without `date_fallback` (Library files, MAPPING.md D112) an unknown start
    leaves DATE out instead of writing the publish time there.
    """
    manifest_tags, _ = chunk_set("CASSINI_PAYLOAD_", manifest, MANIFEST_MIME)
    meeting, audio, integrity = manifest["meeting"], manifest["audio"], manifest["integrity"]
    tags = dict(
        CASSINI_FORMAT=portable.FORMAT_V1,
        CASSINI_PROFILE="ogg-opus",
        CASSINI_PAYLOAD_SCHEMA=SCHEMA,
        CASSINI_TRANSCRIPT_IDS="words",
        CASSINI_TRANSCRIPT_DEFAULT="words",
        CASSINI_DECODE_HINT=HINT,
        CASSINI_MEETING_ID=meeting["id"],
        CASSINI_CREATED_AT=meeting["createdAtUtc"],
        CASSINI_SPEAKER_COUNT=str(len(manifest["speakers"])),
        CASSINI_AUDIO_SAMPLE_RATE="48000",
        CASSINI_AUDIO_CHANNELS=str(audio["channels"]),
        CASSINI_AUDIO_SAMPLE_COUNT=str(audio["sampleCount"]),
        CASSINI_AUDIO_DURATION_MS=str(audio["durationMs"]),
        CASSINI_AUDIO_MATCH_POLICY="exact-opus-audio-v1",
        CASSINI_AUDIO_OPUS_SHA256=integrity["opusAudioSha256"],
        TITLE=meeting["title"],
        # MAPPING.md (D112): a start the person set rides in DATE with their offset.
        DATE=meeting.get("startedAt") or meeting.get("recordedAtUtc", meeting["createdAtUtc"]),
        DESCRIPTION="Zirmeto portable meeting. " + HINT,
    )
    if "recordedAtUtc" in meeting:
        tags["CASSINI_RECORDED_AT_UTC"] = meeting["recordedAtUtc"]
    elif not date_fallback and not meeting.get("startedAt"):
        del tags["DATE"]
    tags.update(manifest_tags)
    tags.update(words_tags)
    return tags


def _pages(stream):
    stream.seek(0)
    while header := stream.read(27):
        if len(header) != 27 or header[:5] != b"OggS\x00":
            raise ValueError("Invalid Ogg page")
        lacing = stream.read(header[26])
        payload = stream.read(sum(lacing))
        if len(lacing) != header[26] or len(payload) != sum(lacing):
            raise ValueError("Truncated Ogg page")
        yield header, lacing, payload


def _page(serial, sequence, flags, granule, lacing, payload):
    header = b"OggS\x00" + struct.pack("<BQIII", flags, granule, serial, sequence, 0) + bytes([len(lacing)])
    data = bytearray(header + lacing + payload)
    struct.pack_into("<I", data, 22, portable.ogg_crc(data))
    return data


def rewrite_tags(stream, output, tags, cancel=None, *, vendor=b"Zirmeto for GNOME"):
    """Replace only headers/framing; retain packet bytes and granule positions.

    `tags` is a {name: value} dict, or a list of raw comment fields (bytes) when a
    caller edits an existing comment vector and keeps every other field as it was.
    """
    head, _comments, _vendor = portable.read_header(stream)
    if head[9] not in (1, 2):
        raise ValueError("Portable Opus accepts one or two channels")
    stream.seek(14)
    serial = struct.unpack("<I", stream.read(4))[0]
    output.write(_page(serial, 0, 2, 0, bytes([len(head)]), head))
    if isinstance(tags, dict):
        fields = [f"{key}={value}".encode() for key, value in tags.items()]
    else:
        fields = [bytes(field) for field in tags]
    packet = b"OpusTags" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", len(fields))
    packet += b"".join(struct.pack("<I", len(field)) + field for field in fields)
    lacing, offset, sequence = bytes([255]) * (len(packet) // 255) + bytes([len(packet) % 255]), 0, 1
    while lacing:
        check_cancel(cancel)
        portion, lacing = lacing[:255], lacing[255:]
        size = sum(portion)
        output.write(_page(serial, sequence, 0 if sequence == 1 else 1, 0, portion, packet[offset : offset + size]))
        sequence += 1
        offset += size
    # Headers can span pages. If a valid source shares the final header page
    # with audio, retain only its audio lacing/payload and clear header continuation.
    packet_index = 0
    for header, lacing, payload in _pages(stream):
        check_cancel(cancel)
        skip_segments = skip_bytes = 0
        if packet_index < 2:
            for size in lacing:
                if packet_index >= 2:
                    break
                skip_segments += 1
                skip_bytes += size
                if size < 255:
                    packet_index += 1
            if skip_segments == len(lacing):
                continue
        flags = header[5] & ~2
        if skip_segments:
            flags &= ~1
        granule = struct.unpack_from("<Q", header, 6)[0]
        output.write(_page(serial, sequence, flags, granule, lacing[skip_segments:], payload[skip_bytes:]))
        sequence += 1
