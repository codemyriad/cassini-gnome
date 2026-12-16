#!/usr/bin/env python3
# SPDX-License-Identifier: CC0-1.0
"""Build the D112 (L-86, L-87) and D116 (D-1289) meeting.json -> .opus -> meeting.json round-trip vectors.

Stdlib only, deterministic, no network, no clock, no app code.
"""
from __future__ import annotations

import base64
from collections.abc import Callable
import gzip
import hashlib
import io
import json
import math
from pathlib import Path
import re
import struct

ROOT = Path(__file__).resolve().parent
LEGACY_MOMENT_AT_RE = re.compile(r"^Moment at \d+:\d{2}(?::\d{2})?$")

CRC_TABLE = []
for _b in range(256):
    _v = _b << 24
    for _ in range(8):
        _v = ((_v << 1) ^ (0x04C11DB7 if _v & 0x80000000 else 0)) & 0xFFFFFFFF
    CRC_TABLE.append(_v)

X_TOP_KEYS = {"id", "revision", "notes", "namePrefix", "namePrefixSource", "published"}
X_MEETING_KEYS = {
    "version",
    "title",
    "titleSource",
    "titleGeneration",
    "summary",
    "speakers",
    "speakerMerges",
    "transcript",
    "etaMinutes",
    "error",
    "quoteOverride",
    "received",
    "recordingDetails",
    "startedAt",
    "startedAtSource",
    "moments",
}


def ogg_page(packets: list[bytes], number: int, granule: int, flags: int) -> bytes:
    segments: list[int] = []
    for pkt in packets:
        segments.extend([255] * (len(pkt) // 255) + [len(pkt) % 255])
    assert len(segments) <= 255
    header = (
        b"OggS"
        + struct.pack("<BBQIII", 0, flags, granule, 0x43415353, number, 0)
        + bytes([len(segments)])
    )
    data = bytearray(header + bytes(segments) + b"".join(packets))
    crc = 0
    for byte in data:
        crc = ((crc << 8) ^ CRC_TABLE[((crc >> 24) ^ byte) & 255]) & 0xFFFFFFFF
    struct.pack_into("<I", data, 22, crc)
    return bytes(data)


def encode_chunk_tags(prefix: str, body: dict) -> dict[str, str]:
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw, mtime=0)
    compressed = compressed[:9] + b"\xff" + compressed[10:]
    encoded = base64.urlsafe_b64encode(compressed).rstrip(b"=").decode("ascii")
    mime = (
        "application/vnd.cassini.portable-meeting+json"
        if prefix == "CASSINI_PAYLOAD_"
        else "application/vnd.cassini.transcript-words+json"
    )
    return {
        f"{prefix}MIME": mime,
        f"{prefix}ENCODING": "base64url+gzip+utf8json",
        f"{prefix}CHUNK_COUNT": "1",
        f"{prefix}SHA256": hashlib.sha256(raw).hexdigest(),
        f"{prefix}RAW_BYTES": str(len(raw)),
        f"{prefix}GZIP_BYTES": str(len(compressed)),
        f"{prefix}000": encoded,
    }


def normalize_moments_for_write(
    moments: list[dict],
    *,
    uuid_factory: Callable[[], str] | None = None,
) -> list[dict]:
    """D116 writer normalization: assign missing UUIDs, omit placeholder labels, preserve IDs and unknown fields."""
    normalized: list[dict] = []
    for moment in moments:
        raw_id = moment.get("id")
        if isinstance(raw_id, str) and len(raw_id) > 0:
            moment_id = raw_id
        else:
            if uuid_factory is None:
                raise ValueError(f"moment missing id requires uuid_factory: {moment!r}")
            moment_id = uuid_factory()

        out: dict = {"id": moment_id}
        for key, value in moment.items():
            if key == "id":
                continue
            if key == "label":
                if isinstance(value, str):
                    trimmed = value.strip()
                    if trimmed and trimmed != "Marked moment" and not LEGACY_MOMENT_AT_RE.fullmatch(trimmed):
                        out["label"] = trimmed
                continue
            out[key] = value
        normalized.append(out)
    normalized.sort(key=lambda m: m["atMs"])
    return normalized


def split_meeting_to_x(
    meeting_json: dict,
    *,
    automatic_title: str | None,
    legacy_passthrough_keys: set[str] | None = None,
    moment_uuid_factory: Callable[[], str] | None = None,
) -> dict:
    meeting_keys = X_MEETING_KEYS - (legacy_passthrough_keys or set())
    x_meeting = {k: v for k, v in meeting_json.items() if k in meeting_keys}
    if "moments" in x_meeting and isinstance(x_meeting["moments"], list):
        x_meeting["moments"] = normalize_moments_for_write(
            x_meeting["moments"],
            uuid_factory=moment_uuid_factory,
        )
    passthrough = {
        k: v
        for k, v in meeting_json.items()
        if k not in X_TOP_KEYS and k not in meeting_keys
    }
    origin = "Received" if isinstance(meeting_json.get("received"), dict) else "Recording"
    x_cm: dict = {
        "schema": 1,
        "sessionId": meeting_json["id"],
        "origin": origin,
        "namePrefix": meeting_json["namePrefix"],
        "revision": meeting_json["revision"],
        "meeting": x_meeting,
        "automaticTitle": automatic_title,
    }
    if "namePrefixSource" in meeting_json:
        x_cm["namePrefixSource"] = meeting_json["namePrefixSource"]
    if passthrough:
        x_cm["passthrough"] = passthrough
    return x_cm


def read_opus_tags_bytes(data: bytes, label: str = "<bytes>") -> dict[str, str]:
    packets: list[bytes] = []
    partial = bytearray()
    with io.BytesIO(data) as stream:
        while len(packets) < 2:
            header = stream.read(27)
            assert len(header) == 27 and header[:4] == b"OggS", label
            lacing = stream.read(header[26])
            payload = stream.read(sum(lacing))
            offset = 0
            for length in lacing:
                partial.extend(payload[offset : offset + length])
                offset += length
                if length < 255:
                    packets.append(bytes(partial))
                    partial.clear()
    pkt = packets[1]
    assert pkt[:8] == b"OpusTags", label
    vendor_len, = struct.unpack_from("<I", pkt, 8)
    offset = 12 + vendor_len
    count, = struct.unpack_from("<I", pkt, offset)
    offset += 4
    tags: dict[str, str] = {}
    for _ in range(count):
        size, = struct.unpack_from("<I", pkt, offset)
        offset += 4
        key, value = pkt[offset : offset + size].decode("utf-8").split("=", 1)
        offset += size
        assert key not in tags, f"duplicate tag {key}"
        tags[key] = value
    return tags


def strip_identity(tags: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in tags.items() if not k.upper().startswith(("ZIRMETO_", "CASSINI_"))}


def build_opus(
    *,
    meeting_json: dict,
    words: dict,
    manifest_speakers: list[dict],
    duration_ms: int,
    created_at_utc: str,
    date_tag: str | None,
    recorded_at_local: str | None,
    manifest_started_at: str | None,
    automatic_title: str | None,
    legacy_passthrough_keys: set[str] | None = None,
    moment_uuid_factory: Callable[[], str] | None = None,
    zirmeto_fixture: bool = False,
    rewrite_source: bytes | None = None,
) -> bytes:
    samples = duration_ms * 48
    count = math.ceil((samples + 312) / 960)
    head = b"OpusHead" + struct.pack("<BBHIhB", 1, 1, 312, 48000, 0, 0)
    silence = bytes.fromhex("f8fffe")

    digest = hashlib.sha256(b"org.cassini.opus-packets/1\0")
    canonical_head = bytearray(head)
    canonical_head[12:16] = bytes(4)
    digest.update(b"H" + struct.pack("<Q", len(head)) + canonical_head)
    for _ in range(count):
        digest.update(b"A" + struct.pack("<Q", len(silence)) + silence)
    digest.update(b"E" + struct.pack("<QQ", count, samples))
    audio_sha = digest.hexdigest()

    displayed_title = meeting_json["title"] or automatic_title or "Untitled meeting"
    word_tags = encode_chunk_tags("CASSINI_TX_MAIN_PAYLOAD_", words)
    word_ref = {
        "prefix": "ZIRMETO_TX_MAIN_PAYLOAD_" if zirmeto_fixture else "CASSINI_TX_MAIN_PAYLOAD_",
        "chunkCount": 1,
        "sha256": word_tags["CASSINI_TX_MAIN_PAYLOAD_SHA256"],
        "rawBytes": int(word_tags["CASSINI_TX_MAIN_PAYLOAD_RAW_BYTES"]),
        "gzipBytes": int(word_tags["CASSINI_TX_MAIN_PAYLOAD_GZIP_BYTES"]),
        "mime": "application/vnd.cassini.transcript-words+json",
        "encoding": "base64url+gzip+utf8json",
    }

    manifest_meeting: dict = {
        "id": "mtg_" + audio_sha,
        "title": displayed_title,
        "createdAtUtc": created_at_utc,
        "durationMs": duration_ms,
    }
    if manifest_started_at is not None:
        manifest_meeting["startedAt"] = manifest_started_at
    if recorded_at_local is not None:
        manifest_meeting["recordedAtLocal"] = recorded_at_local

    x_block: dict = {
        "codemyriad.io": split_meeting_to_x(
            meeting_json,
            automatic_title=automatic_title,
            legacy_passthrough_keys=legacy_passthrough_keys,
            moment_uuid_factory=moment_uuid_factory,
        ),
    }
    if meeting_json.get("notes"):
        x_block["gocassini.com"] = {"notes": meeting_json["notes"]}

    manifest = {
        "kind": "cassini-portable-meeting",
        "version": 1,
        "profile": "ogg-opus",
        "meeting": manifest_meeting,
        "audio": {
            "container": "ogg",
            "codec": "opus",
            "sampleRate": 48000,
            "channels": 1,
            "sampleCount": samples,
            "durationMs": duration_ms,
        },
        "integrity": {
            "matchPolicy": "exact-opus-audio-v1",
            "opusAudioSha256": audio_sha,
            "sampleRate": 48000,
            "channels": 1,
            "sampleCount": samples,
            "durationMs": duration_ms,
        },
        "speakers": manifest_speakers,
        "transcripts": [
            {
                "id": "main",
                "role": "raw-asr",
                "default": True,
                "format": "cassini.words.v1",
                "wordCount": len(words["items"]),
                "payloadRef": word_ref,
            }
        ],
        "x": x_block,
    }

    tags = strip_identity(read_opus_tags_bytes(rewrite_source)) if rewrite_source else {}
    tags["TITLE"] = displayed_title
    if date_tag is not None:
        tags["DATE"] = date_tag
    tags.update(
        {
            "CASSINI_FORMAT": "org.cassini.portable-meeting/1",
            "CASSINI_PROFILE": "ogg-opus",
            "CASSINI_PAYLOAD_SCHEMA": "https://format.gocassini.com/schema/cassini-portable-meeting-manifest-v1.schema.json",
            "CASSINI_SPEAKER_COUNT": str(len(manifest_speakers)),
            "CASSINI_TRANSCRIPT_IDS": "main",
            "CASSINI_TRANSCRIPT_DEFAULT": "main",
            "CASSINI_AUDIO_SAMPLE_RATE": "48000",
            "CASSINI_AUDIO_CHANNELS": "1",
            "CASSINI_AUDIO_SAMPLE_COUNT": str(samples),
            "CASSINI_AUDIO_DURATION_MS": str(duration_ms),
            "CASSINI_AUDIO_MATCH_POLICY": "exact-opus-audio-v1",
            "CASSINI_AUDIO_OPUS_SHA256": audio_sha,
            "CASSINI_DECODE_HINT": "Concatenate CASSINI_PAYLOAD_000..N for the manifest; for a transcript body concatenate CASSINI_TX_<ID>_PAYLOAD_000..N. Each chunk set: base64url decode, gzip decompress, parse UTF-8 JSON.",
            **encode_chunk_tags("CASSINI_PAYLOAD_", manifest),
            **word_tags,
        }
    )

    # D124 reader fixture only. Production stays on the legacy family.
    if zirmeto_fixture:
        tags = {key.replace("CASSINI_", "ZIRMETO_", 1): value for key, value in tags.items()}
        tags["ZIRMETO_DECODE_HINT"] = tags["ZIRMETO_DECODE_HINT"].replace("CASSINI_", "ZIRMETO_")

    comments = [(f"{k}={v}").encode("utf-8") for k, v in sorted(tags.items())]
    vendor = b"Cassini D112 CC0 round-trip vector"
    opus_tags = (
        b"OpusTags"
        + struct.pack("<I", len(vendor))
        + vendor
        + struct.pack("<I", len(comments))
        + b"".join(struct.pack("<I", len(c)) + c for c in comments)
    )

    out = bytearray(ogg_page([head], 0, 0, 2) + ogg_page([opus_tags], 1, 0, 0))
    for start in range(0, count, 255):
        amount = min(255, count - start)
        last = start + amount == count
        granule = samples + 312 if last else (start + amount) * 960
        out += ogg_page([silence] * amount, 2 + start // 255, granule, 4 if last else 0)
    return bytes(out)


def build_all() -> dict[str, bytes]:
    # Vector 1: speakers[].background: true (D112 / L-86)
    bg_meeting = {
        "version": 1,
        "revision": 4,
        "id": "11111111-2222-4333-8444-555555555555",
        "title": "Project sync",
        "titleSource": "user",
        "notes": [],
        "speakers": [
            {"id": "spk-1", "name": "Sam", "provenance": "user", "colourIndex": 0},
            {"id": "spk-2", "name": "Robin", "provenance": "user", "colourIndex": 1},
            {
                "id": "spk-3",
                "name": "Marta",
                "provenance": "user",
                "colourIndex": 2,
                "background": True,
            },
            {
                "id": "spk-4",
                "name": None,
                "provenance": "unnamed",
                "colourIndex": 3,
                "background": True,
            },
        ],
        "transcript": {
            "status": "done",
            "reference": {
                "kind": "sidecar",
                "file": "transcript.json",
                "format": "cassini.words.v1",
            },
            "model": "whistle",
        },
        "etaMinutes": None,
        "error": None,
        "quoteOverride": None,
        "received": None,
        "namePrefix": "2026-11-23--14.36-",
        "namePrefixSource": "recorded",
    }
    bg_words = {
        "format": "cassini.words.v1",
        "language": "en",
        "items": [
            {"speaker": "spk-1", "startMs": 1000, "endMs": 4000, "text": "Let us review the schedule."},
            {"speaker": "spk-2", "startMs": 4500, "endMs": 8000, "text": "The first part lands this week."},
            {"speaker": "spk-3", "startMs": 8500, "endMs": 10500, "text": "Table by the window is free."},
            {"speaker": "spk-4", "startMs": 11000, "endMs": 13000, "text": "Two espressos please."},
            {"speaker": "spk-1", "startMs": 14000, "endMs": 17000, "text": "Great, I will book the room."},
        ],
    }
    bg_manifest_speakers = [
        {"id": "spk-1", "label": "Sam"},
        {"id": "spk-2", "label": "Robin"},
        {"id": "spk-3", "label": "Marta"},
        {"id": "spk-4", "label": "Speaker 4"},
    ]
    bg_args = dict(
        meeting_json=bg_meeting,
        words=bg_words,
        manifest_speakers=bg_manifest_speakers,
        duration_ms=20000,
        created_at_utc="2026-11-23T13:37:00Z",
        date_tag="2026-11-23T14:36:00+01:00",
        recorded_at_local="2026-11-23T14:36:00",
        manifest_started_at="2026-11-23T14:36:00+01:00",
        automatic_title="Project sync",
    )
    bg_opus = build_opus(**bg_args)
    multilingual = dict(bg_words, language="it", items=[
        dict(bg_words["items"][0], text="Ciao, José!"),
        dict(bg_words["items"][1], text="Bonjour, ça va ?"),
    ])
    identity_args = dict(bg_args, words=multilingual)
    identity_current = build_opus(**identity_args, zirmeto_fixture=True)
    edited = build_opus(**dict(
        identity_args,
        rewrite_source=identity_current,
        meeting_json=dict(bg_meeting, title="Revised schedule", revision=5),
        words=dict(multilingual, items=[
            dict(multilingual["items"][0], text="Buongiorno, José!"),
            multilingual["items"][1],
        ]),
    ))
    bg_expected = {
        "vector": "background-voice",
        "decision": "D112 (L-86)",
        "rebuiltMeetingJson": bg_meeting,
        "manifestSpeakers": bg_manifest_speakers,
        "speakerCountTag": "4",
        "visibleSpeakerIds": ["spk-1", "spk-2"],
        "backgroundSpeakerIds": ["spk-3", "spk-4"],
        "libraryRowNames": ["Sam", "Robin"],
        "foldedRuns": [{"count": 2, "speakerIds": ["spk-3", "spk-4"]}],
        "preservedNameOnBackgroundSpeaker": {"id": "spk-3", "name": "Marta"},
    }

    # Vector 2: startedAt + startedAtSource: "user" (D112 / L-87)
    date_meeting = {
        "version": 1,
        "revision": 2,
        "id": "66666666-7777-4888-8999-aaaaaaaaaaaa",
        "title": "Imported recorder clip",
        "titleSource": "user",
        "notes": [],
        "speakers": [
            {"id": "spk-1", "name": "Sam", "provenance": "user", "colourIndex": 0},
        ],
        "transcript": {
            "status": "done",
            "reference": {
                "kind": "embedded",
                "file": "recorder-clip.opus",
                "transcriptId": "main",
            },
            "model": "whistle",
        },
        "etaMinutes": None,
        "error": None,
        "quoteOverride": None,
        "received": {
            "originalName": "recorder-clip.opus",
            "originalFolderName": "Downloads",
            "sha256": "0" * 64,
            "importedAtMs": 1795508100000,
        },
        "namePrefix": "2026-11-24--09.15-",
        "namePrefixSource": "import-time",
        "startedAt": "2026-11-23T14:36:00+01:00",
        "startedAtSource": "user",
    }
    date_words = {
        "format": "cassini.words.v1",
        "language": "en",
        "items": [
            {"speaker": "spk-1", "startMs": 500, "endMs": 3500, "text": "Notes from the field recorder."},
        ],
    }
    date_manifest_speakers = [{"id": "spk-1", "label": "Sam"}]
    date_opus = build_opus(
        meeting_json=date_meeting,
        words=date_words,
        manifest_speakers=date_manifest_speakers,
        duration_ms=10000,
        created_at_utc="2026-11-24T08:15:00Z",
        date_tag="2026-11-23T14:36:00+01:00",
        recorded_at_local="2026-11-23T14:36:00",
        manifest_started_at="2026-11-23T14:36:00+01:00",
        automatic_title="recorder-clip",
    )
    date_expected = {
        "vector": "user-started-at",
        "decision": "D112 (L-87)",
        "rebuiltMeetingJson": date_meeting,
        "dateTag": "2026-11-23T14:36:00+01:00",
        "manifestStartedAt": "2026-11-23T14:36:00+01:00",
        "manifestRecordedAtLocal": "2026-11-23T14:36:00",
        "manifestCreatedAtUtc": "2026-11-24T08:15:00Z",
        "namePrefixUnchanged": "2026-11-24--09.15-",
        "namePrefixSourceUnchanged": "import-time",
        "fileRenamed": False,
        "inDateUnknownGroup": False,
    }

    # Vector 3: legacy pre-D112 synthesized publish-time DATE with namePrefixSource: "import-time"
    legacy_meeting = {
        "version": 1,
        "revision": 1,
        "id": "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff",
        "title": "Legacy unknown-start clip",
        "titleSource": "user",
        "notes": [],
        "speakers": [
            {"id": "spk-1", "name": "Sam", "provenance": "user", "colourIndex": 0},
        ],
        "transcript": {
            "status": "done",
            "reference": {
                "kind": "embedded",
                "file": "legacy-clip.opus",
                "transcriptId": "main",
            },
            "model": "whistle",
        },
        "etaMinutes": None,
        "error": None,
        "quoteOverride": None,
        "received": {
            "originalName": "legacy-clip.opus",
            "originalFolderName": "Downloads",
            "sha256": "1" * 64,
            "importedAtMs": 1795508100000,
        },
        "namePrefix": "2026-11-24--09.15-",
        "namePrefixSource": "import-time",
    }
    legacy_words = {
        "format": "cassini.words.v1",
        "language": "en",
        "items": [
            {"speaker": "spk-1", "startMs": 500, "endMs": 3000, "text": "Imported without a recording date."},
        ],
    }
    legacy_manifest_speakers = [{"id": "spk-1", "label": "Sam"}]
    # Pre-D112 writers (under superseded S-12 §11 step-3a #8) could write publish time into DATE.
    legacy_opus = build_opus(
        meeting_json=legacy_meeting,
        words=legacy_words,
        manifest_speakers=legacy_manifest_speakers,
        duration_ms=8000,
        created_at_utc="2026-11-24T08:15:00Z",
        date_tag="2026-11-24T09:15:00+01:00",
        recorded_at_local=None,
        manifest_started_at=None,
        automatic_title="legacy-clip",
    )
    legacy_expected = {
        "vector": "legacy-import-time-date",
        "decision": "D112 (L-87, supersedes S-12 §11 step-3a #8)",
        "rebuiltMeetingJson": legacy_meeting,
        "legacyDateTagPresent": "2026-11-24T09:15:00+01:00",
        "manifestCreatedAtUtc": "2026-11-24T08:15:00Z",
        "namePrefixSource": "import-time",
        "legacySynthesizedDateExcluded": True,
        "resolvedStartMs": None,
        "inDateUnknownGroup": True,
    }

    # Vector 4: portable marked moments (D116 / D-1289)
    moments_meeting = {
        "version": 1,
        "revision": 3,
        "id": "cccccccc-dddd-4eee-8fff-111111111111",
        "title": "Design review",
        "titleSource": "user",
        "notes": [
            {"atMs": 2000, "text": "Legacy note stays in gocassini.com"},
        ],
        "moments": [
            {
                "id": "10000000-0000-4000-8000-000000000001",
                "atMs": 0,
                "label": "Kickoff",
            },
            {
                "id": "10000000-0000-4000-8000-000000000002",
                "atMs": 4500,
            },
            {
                "id": "10000000-0000-4000-8000-000000000003",
                "atMs": 14000,
                "label": "Action item",
                "futureMeta": {"source": "ios"},
            },
        ],
        "speakers": [
            {"id": "spk-1", "name": "Sam", "provenance": "user", "colourIndex": 0},
            {"id": "spk-2", "name": "Robin", "provenance": "user", "colourIndex": 1},
        ],
        "transcript": {
            "status": "done",
            "reference": {
                "kind": "sidecar",
                "file": "transcript.json",
                "format": "cassini.words.v1",
            },
            "model": "whistle",
        },
        "etaMinutes": None,
        "error": None,
        "quoteOverride": None,
        "received": None,
        "namePrefix": "2026-12-08--10.00-",
        "namePrefixSource": "recorded",
    }
    moments_words = {
        "format": "cassini.words.v1",
        "language": "en",
        "items": [
            {"speaker": "spk-1", "startMs": 0, "endMs": 3200, "text": "Welcome to the design review."},
            {"speaker": "spk-2", "startMs": 4500, "endMs": 8500, "text": "Marked moments travel in the Opus file."},
            {"speaker": "spk-1", "startMs": 14000, "endMs": 17500, "text": "Let us ship the contract first."},
        ],
    }
    moments_manifest_speakers = [
        {"id": "spk-1", "label": "Sam"},
        {"id": "spk-2", "label": "Robin"},
    ]
    moments_opus = build_opus(
        meeting_json=moments_meeting,
        words=moments_words,
        manifest_speakers=moments_manifest_speakers,
        duration_ms=20000,
        created_at_utc="2026-12-08T09:01:00Z",
        date_tag="2026-12-08T10:00:00+01:00",
        recorded_at_local="2026-12-08T10:00:00",
        manifest_started_at="2026-12-08T10:00:00+01:00",
        automatic_title="Design review",
    )
    moments_expected = {
        "vector": "marked-moments",
        "decision": "D116 (D-1289, supersedes D53.1 for marked moments)",
        "rebuiltMeetingJson": moments_meeting,
        "momentsCount": 3,
        "momentsAtMsSorted": [0, 4500, 14000],
        "dedupeWindowMs": 1000,
        "legacyNotesUntouched": moments_meeting["notes"],
        "markdownGoldenFile": "marked-moments.md",
    }
    moments_markdown = (
        "# Design review\n"
        "\n"
        "Tuesday 8 December 2026, 10:00 · under 1 min\n"
        "\n"
        "Speakers: Sam, Robin\n"
        "\n"
        "## Transcript\n"
        "\n"
        "**Sam** · 00:00:00\n"
        "Welcome to the design review.\n"
        "\n"
        "**Robin** · 00:00:04\n"
        "Marked moments travel in the Opus file.\n"
        "\n"
        "**Sam** · 00:00:14\n"
        "Let us ship the contract first.\n"
        "\n"
        "## Notes\n"
        "\n"
        "- 00:00:02 Legacy note stays in gocassini.com\n"
    ).encode("utf-8")

    # Vector 5: mixed-version passthrough.moments written by a pre-D116 Mac/GNOME edit (D116 / D-1289)
    passthrough_meeting = {
        "version": 1,
        "revision": 5,
        "id": "dddddddd-eeee-4fff-8000-222222222222",
        "title": "Mixed-version edit",
        "titleSource": "user",
        "notes": [],
        "moments": [
            {"atMs": 1200, "futureMeta": {"origin": "legacy-ios"}},
            {
                "id": "10000000-0000-4000-8000-000000000010",
                "atMs": 6000,
                "label": "Marked moment",
            },
            {
                "id": "10000000-0000-4000-8000-000000000011",
                "atMs": 12000,
                "label": "Follow-up",
            },
        ],
        "speakers": [
            {"id": "spk-1", "name": "Sam", "provenance": "user", "colourIndex": 0},
        ],
        "transcript": {
            "status": "done",
            "reference": {
                "kind": "sidecar",
                "file": "transcript.json",
                "format": "cassini.words.v1",
            },
            "model": "whistle",
        },
        "etaMinutes": None,
        "error": None,
        "quoteOverride": None,
        "received": None,
        "namePrefix": "2026-12-08--11.00-",
        "namePrefixSource": "recorded",
        "legacyAppKey": 42,
    }
    passthrough_words = {
        "format": "cassini.words.v1",
        "language": "en",
        "items": [
            {"speaker": "spk-1", "startMs": 1200, "endMs": 5000, "text": "Edited on an older desktop build."},
        ],
    }
    passthrough_manifest_speakers = [{"id": "spk-1", "label": "Sam"}]
    passthrough_opus = build_opus(
        meeting_json=passthrough_meeting,
        words=passthrough_words,
        manifest_speakers=passthrough_manifest_speakers,
        duration_ms=15000,
        created_at_utc="2026-12-08T10:01:00Z",
        date_tag="2026-12-08T11:00:00+01:00",
        recorded_at_local="2026-12-08T11:00:00",
        manifest_started_at="2026-12-08T11:00:00+01:00",
        automatic_title="Mixed-version edit",
        legacy_passthrough_keys={"moments"},
    )
    passthrough_injected_ids = ["10000000-0000-4000-8000-000000000009"]
    passthrough_expected = {
        "vector": "marked-moments-passthrough",
        "decision": "D116 (D-1289, mixed-version pre-D116 passthrough.moments compatibility)",
        "rebuiltMeetingJson": passthrough_meeting,
        "injectedMomentIds": passthrough_injected_ids,
        "migratedX": split_meeting_to_x(
            passthrough_meeting,
            automatic_title="Mixed-version edit",
            moment_uuid_factory=iter(passthrough_injected_ids).__next__,
        ),
    }

    # Vector 6: mark-moment writer/reader behaviour vector (dedupe boundaries, sort, entry points, id/label normalization, remove)
    m_a = {"id": "20000000-0000-4000-8000-000000000001", "atMs": 0}
    m_b = {"id": "20000000-0000-4000-8000-000000000002", "atMs": 4500}
    m_c = {"id": "20000000-0000-4000-8000-000000000003", "atMs": 14000}
    m_5000 = {"id": "20000000-0000-4000-8000-000000000005", "atMs": 5000}
    m_4000 = {"id": "20000000-0000-4000-8000-000000000004", "atMs": 4000}
    m_6000 = {"id": "20000000-0000-4000-8000-000000000006", "atMs": 6000}
    m_5999 = {"id": "20000000-0000-4000-8000-000000000007", "atMs": 5999}
    mark_moment_vector = {
        "version": 1,
        "decision": "D116 (D-1289)",
        "dedupeWindowMs": 1000,
        "markCases": [
            {
                "name": "empty-list",
                "existing": [],
                "insert": m_5000,
                "expectedAdded": True,
                "expectedMoments": [m_5000],
            },
            {
                "name": "out-of-order-insert",
                "existing": [m_a, m_c],
                "insert": m_b,
                "expectedAdded": True,
                "expectedMoments": [m_a, m_b, m_c],
            },
            {
                "name": "equal-at-ms-deduped",
                "existing": [m_5000],
                "insert": {"id": "20000000-0000-4000-8000-000000000099", "atMs": 5000},
                "expectedAdded": False,
                "expectedMoments": [m_5000],
            },
            {
                "name": "plus-999ms-deduped",
                "existing": [m_5000],
                "insert": {"id": "20000000-0000-4000-8000-000000000098", "atMs": 5999},
                "expectedAdded": False,
                "expectedMoments": [m_5000],
            },
            {
                "name": "minus-999ms-deduped",
                "existing": [m_5000],
                "insert": {"id": "20000000-0000-4000-8000-000000000097", "atMs": 4001},
                "expectedAdded": False,
                "expectedMoments": [m_5000],
            },
            {
                "name": "plus-1000ms-accepted",
                "existing": [m_5000],
                "insert": m_6000,
                "expectedAdded": True,
                "expectedMoments": [m_5000, m_6000],
            },
            {
                "name": "minus-1000ms-accepted",
                "existing": [m_5000],
                "insert": m_4000,
                "expectedAdded": True,
                "expectedMoments": [m_4000, m_5000],
            },
            {
                "name": "between-1000ms-and-999ms-deduped",
                "existing": [m_4000, m_5999],
                "insert": m_5000,
                "expectedAdded": False,
                "expectedMoments": [m_4000, m_5999],
            },
            {
                "name": "between-1000ms-and-1000ms-accepted",
                "existing": [m_4000, m_6000],
                "insert": m_5000,
                "expectedAdded": True,
                "expectedMoments": [m_4000, m_5000, m_6000],
            },
        ],
        "entryPointCases": [
            {
                "name": "turn-context-menu-uses-first-word-start",
                "source": "turnContextMenu",
                "turnFirstWordStartMs": 4500,
                "playheadMs": 12345,
                "expectedAtMs": 4500,
            },
            {
                "name": "player-bar-uses-playhead",
                "source": "playerBar",
                "turnFirstWordStartMs": 4500,
                "playheadMs": 12345,
                "expectedAtMs": 12345,
            },
            {
                "name": "desktop-shortcut-playback-uses-playhead",
                "source": "shortcutPlayback",
                "turnFirstWordStartMs": 4500,
                "playheadMs": 12345,
                "expectedAtMs": 12345,
            },
            {
                "name": "recording-control-uses-recording-position",
                "source": "recording",
                "recordingMs": 8200,
                "expectedAtMs": 8200,
            },
        ],
        "readerNormalizationCases": [
            {
                "name": "legacy-marked-moment-label-stripped",
                "input": {
                    "id": "30000000-0000-4000-8000-000000000001",
                    "atMs": 1000,
                    "label": "Marked moment",
                },
                "expectedLabel": None,
                "requiresIdAssignmentOnWrite": False,
            },
            {
                "name": "legacy-moment-at-mmss-label-stripped",
                "input": {
                    "id": "30000000-0000-4000-8000-000000000002",
                    "atMs": 4000,
                    "label": "Moment at 0:04",
                },
                "expectedLabel": None,
                "requiresIdAssignmentOnWrite": False,
            },
            {
                "name": "legacy-moment-at-hhmmss-label-stripped",
                "input": {
                    "id": "30000000-0000-4000-8000-000000000003",
                    "atMs": 3723000,
                    "label": "Moment at 1:02:03",
                },
                "expectedLabel": None,
                "requiresIdAssignmentOnWrite": False,
            },
            {
                "name": "whitespace-only-label-stripped",
                "input": {
                    "id": "30000000-0000-4000-8000-000000000004",
                    "atMs": 8000,
                    "label": "   ",
                },
                "expectedLabel": None,
                "requiresIdAssignmentOnWrite": False,
            },
            {
                "name": "user-label-preserved",
                "input": {
                    "id": "30000000-0000-4000-8000-000000000005",
                    "atMs": 10000,
                    "label": "Action item",
                },
                "expectedLabel": "Action item",
                "requiresIdAssignmentOnWrite": False,
            },
            {
                "name": "missing-id-accepted-and-assigned-on-write",
                "input": {"atMs": 12000},
                "expectedLabel": None,
                "requiresIdAssignmentOnWrite": True,
            },
        ],
        "removeCases": [
            {
                "name": "remove-by-id",
                "existing": [m_a, m_b, m_c],
                "removeId": m_b["id"],
                "expectedMoments": [m_a, m_c],
            },
            {
                "name": "remove-unknown-id-noop",
                "existing": [m_a, m_c],
                "removeId": "99999999-9999-4999-8999-999999999999",
                "expectedMoments": [m_a, m_c],
            },
        ],
    }

    # D123: an older writer preserves the local summary as an unknown key.
    original = "Board meeting Q4"
    transcript = "Sam: Imported without a recording date."
    received = {
        **legacy_meeting,
        "id": "e708b348-bc7b-470e-a3cd-4021cb5b347b",
        "titleSource": "meeting-window",
        "title": None,
        "summary": {
            "markdown": (
                "# Meeting Summary\n## Overview\nSam imported a recording."
                "\n## Key Points\nThe recording date was missing."
                "\n## Decisions\nNone.\n## Action Items\nNone."
                "\n## Open Questions\nNone.\n## Next Step\nNone."
            ),
            "modelId": "gemma-4-e4b-it-q4_k_m@" + "a" * 64,
            "promptVersion": "strict-v3-act",
            "generatedAtUtc": "2026-12-15T10:20:30Z",
            "transcriptDigest": hashlib.sha256(transcript.encode()).hexdigest(),
            "futureMeta": {"revision": 2},
        },
    }
    received_opus = build_opus(
        meeting_json=received, words=legacy_words, manifest_speakers=legacy_manifest_speakers,
        duration_ms=8000, created_at_utc="2026-11-24T08:15:00Z", date_tag=None,
        recorded_at_local=None, manifest_started_at=None, automatic_title=original,
        legacy_passthrough_keys={"summary"},
    )
    current = split_meeting_to_x(received, automatic_title=original)
    received_expected = {
        "inputTranscript": transcript,
        "displayTitle": original,
        "allowedTitleStages": [],
        "currentWriter": current,
        "invalidDuplicate": {**current, "passthrough": {"summary": received["summary"]}},
        "invalidTitleSources": ["default", "auto-instant", "auto-refined"],
    }

    def dump_json(obj: dict) -> bytes:
        return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    return {
        "background-voice.meeting.json": dump_json(bg_meeting),
        "background-voice.opus": bg_opus,
        "identity-legacy.opus": build_opus(**identity_args),
        "identity-zirmeto.opus": identity_current,
        "identity-edited.opus": edited,
        "background-voice.expected.json": dump_json(bg_expected),
        "user-started-at.meeting.json": dump_json(date_meeting),
        "user-started-at.opus": date_opus,
        "user-started-at.expected.json": dump_json(date_expected),
        "legacy-import-time-date.meeting.json": dump_json(legacy_meeting),
        "legacy-import-time-date.opus": legacy_opus,
        "legacy-import-time-date.expected.json": dump_json(legacy_expected),
        "marked-moments.meeting.json": dump_json(moments_meeting),
        "marked-moments.opus": moments_opus,
        "marked-moments.expected.json": dump_json(moments_expected),
        "marked-moments.md": moments_markdown,
        "marked-moments-passthrough.meeting.json": dump_json(passthrough_meeting),
        "marked-moments-passthrough.opus": passthrough_opus,
        "marked-moments-passthrough.expected.json": dump_json(passthrough_expected),
        "received-summary.meeting.json": dump_json(received),
        "received-summary.opus": received_opus,
        "received-summary.expected.json": dump_json(received_expected),
        "mark-moment.json": dump_json(mark_moment_vector),
    }


def main() -> None:
    artifacts = build_all()
    sha_manifest: dict[str, dict] = {}
    for name, data in sorted(artifacts.items()):
        (ROOT / name).write_bytes(data)
        sha_manifest[name] = {
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "source": "generated by build.py",
        }
    (ROOT / "SHA256.json").write_text(
        json.dumps(sha_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Built {len(artifacts)} round-trip vector files and SHA256.json")


if __name__ == "__main__":
    main()
