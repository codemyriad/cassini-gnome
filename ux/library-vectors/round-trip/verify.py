#!/usr/bin/env python3
# SPDX-License-Identifier: CC0-1.0
"""Verify the D112 (L-86, L-87) and D116 (D-1289) meeting.json -> .opus -> meeting.json round-trip vectors."""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build as rt_build  # noqa: E402

RFC3339_OFFSET_RE = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:Z|\+(?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00)|-(?:00:(?:0[1-9]|[1-5][0-9])|(?:0[1-9]|1[01]):[0-5][0-9]|12:00))$"
)
LOCAL_WALL_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
LEGACY_MOMENT_AT_RE = re.compile(r"^Moment at \d+:\d{2}(?::\d{2})?$")


read_opus_tags_bytes = rt_build.read_opus_tags_bytes


def read_opus_tags(path: Path) -> dict[str, str]:
    return read_opus_tags_bytes(path.read_bytes(), str(path))


def decode_chunk_set(tags: dict[str, str], prefix: str) -> dict:
    count = int(tags[prefix + "CHUNK_COUNT"])
    encoded = "".join(tags[f"{prefix}{i:03d}"] for i in range(count))
    gz = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    assert len(gz) == int(tags[prefix + "GZIP_BYTES"])
    raw = gzip.decompress(gz)
    assert len(raw) == int(tags[prefix + "RAW_BYTES"])
    assert hashlib.sha256(raw).hexdigest() == tags[prefix + "SHA256"]
    return json.loads(raw.decode("utf-8"))


def rebuild_meeting_json(manifest: dict) -> dict:
    """Exact MAPPING.md rebuild rule: .opus manifest -> meeting.json."""
    x = manifest["x"]["codemyriad.io"]
    if x["meeting"].keys() & x.get("passthrough", {}).keys():
        raise ValueError("duplicate meeting and passthrough key")
    gc = manifest["x"].get("gocassini.com", {})
    rebuilt = {
        "id": x["sessionId"],
        "revision": x["revision"],
        "namePrefix": x["namePrefix"],
        "notes": gc.get("notes", []),
        **x["meeting"],
        **x.get("passthrough", {}),
    }
    if "namePrefixSource" in x:
        rebuilt["namePrefixSource"] = x["namePrefixSource"]
    return rebuilt


def verify_received_summary() -> None:
    meeting = json.loads((HERE / "received-summary.meeting.json").read_text())
    expected = json.loads((HERE / "received-summary.expected.json").read_text())
    tags = read_opus_tags(HERE / "received-summary.opus")
    manifest = decode_chunk_set(tags, "CASSINI_PAYLOAD_")
    old = manifest["x"]["codemyriad.io"]
    assert old["origin"] == "Received" and old["meeting"]["title"] is None
    assert old["meeting"]["titleSource"] == "meeting-window"
    assert old["automaticTitle"] == tags["TITLE"] == manifest["meeting"]["title"] == expected["displayTitle"]
    fallback = old["meeting"]["title"] is None and not old["automaticTitle"]
    assert (["instant", "refined"] if fallback else []) == expected["allowedTitleStages"]
    assert "summary" not in manifest and "summary" not in old["meeting"]
    assert old["passthrough"] == {"summary": meeting["summary"]}
    assert hashlib.sha256(expected["inputTranscript"].encode()).hexdigest() == meeting["summary"]["transcriptDigest"]
    rebuilt = rebuild_meeting_json(manifest)
    assert rebuilt == meeting
    current = rt_build.split_meeting_to_x(rebuilt, automatic_title=old["automaticTitle"])
    assert current == expected["currentWriter"]
    assert current["meeting"]["summary"] == meeting["summary"] and "passthrough" not in current
    assert rebuild_meeting_json({"x": {"codemyriad.io": current}}) == meeting
    try:
        rebuild_meeting_json({"x": {"codemyriad.io": expected["invalidDuplicate"]}})
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate summary accepted")


def verify_background_voice() -> None:
    meeting_in = json.loads((HERE / "background-voice.meeting.json").read_text(encoding="utf-8"))
    expected = json.loads((HERE / "background-voice.expected.json").read_text(encoding="utf-8"))
    tags = read_opus_tags(HERE / "background-voice.opus")
    manifest = decode_chunk_set(tags, "CASSINI_PAYLOAD_")
    words = decode_chunk_set(tags, "CASSINI_TX_MAIN_PAYLOAD_")

    # Round-trip meeting.json -> .opus -> meeting.json
    rebuilt = rebuild_meeting_json(manifest)
    assert rebuilt == meeting_in == expected["rebuiltMeetingJson"]

    # Schema constraints on background flag: const true when present, absent otherwise
    x_speakers = manifest["x"]["codemyriad.io"]["meeting"]["speakers"]
    for spk in x_speakers:
        if "background" in spk:
            assert spk["background"] is True, spk
    bg_ids = [s["id"] for s in x_speakers if s.get("background") is True]
    vis_ids = [s["id"] for s in x_speakers if not s.get("background")]
    assert bg_ids == expected["backgroundSpeakerIds"]
    assert vis_ids == expected["visibleSpeakerIds"]

    # Name is preserved on background speaker so toggling off restores it
    preserved = next(s for s in x_speakers if s["id"] == expected["preservedNameOnBackgroundSpeaker"]["id"])
    assert preserved["name"] == expected["preservedNameOnBackgroundSpeaker"]["name"]
    assert preserved["background"] is True

    # Manifest speakers[] keeps all original transcript speaker ids unchanged
    assert manifest["speakers"] == expected["manifestSpeakers"]
    assert tags["CASSINI_SPEAKER_COUNT"] == expected["speakerCountTag"]
    assert {item["speaker"] for item in words["items"]} == {s["id"] for s in manifest["speakers"]}

    # Row meta names leave out background speakers
    row_names = [s["name"] for s in x_speakers if not s.get("background") and s["name"]]
    assert row_names == expected["libraryRowNames"]

    # Folded consecutive background turns count distinct voices in that run
    bg_set = set(bg_ids)
    runs = []
    cur: list[str] = []
    for item in words["items"]:
        if item["speaker"] in bg_set:
            if item["speaker"] not in cur:
                cur.append(item["speaker"])
        elif cur:
            runs.append({"count": len(cur), "speakerIds": cur})
            cur = []
    if cur:
        runs.append({"count": len(cur), "speakerIds": cur})
    assert runs == expected["foldedRuns"]


def verify_user_started_at() -> None:
    meeting_in = json.loads((HERE / "user-started-at.meeting.json").read_text(encoding="utf-8"))
    expected = json.loads((HERE / "user-started-at.expected.json").read_text(encoding="utf-8"))
    tags = read_opus_tags(HERE / "user-started-at.opus")
    manifest = decode_chunk_set(tags, "CASSINI_PAYLOAD_")
    decode_chunk_set(tags, "CASSINI_TX_MAIN_PAYLOAD_")

    # Round-trip meeting.json -> .opus -> meeting.json
    rebuilt = rebuild_meeting_json(manifest)
    assert rebuilt == meeting_in == expected["rebuiltMeetingJson"]

    x = manifest["x"]["codemyriad.io"]
    x_meeting = x["meeting"]
    assert x_meeting["startedAtSource"] == "user"
    assert RFC3339_OFFSET_RE.fullmatch(x_meeting["startedAt"])
    assert not x_meeting["startedAt"].endswith("-00:00")
    assert "startedAt" not in x.get("passthrough", {})
    assert "startedAtSource" not in x.get("passthrough", {})

    # Projected DATE, manifest meeting.startedAt, and recordedAtLocal (no offset/zone/fraction)
    assert tags["DATE"] == expected["dateTag"] == x_meeting["startedAt"]
    assert manifest["meeting"]["startedAt"] == expected["manifestStartedAt"] == x_meeting["startedAt"]
    rec_local = manifest["meeting"]["recordedAtLocal"]
    assert LOCAL_WALL_RE.fullmatch(rec_local)
    assert rec_local == expected["manifestRecordedAtLocal"] == x_meeting["startedAt"][:19]

    # createdAtUtc and namePrefix/namePrefixSource are untouched (no rename)
    assert manifest["meeting"]["createdAtUtc"] == expected["manifestCreatedAtUtc"]
    assert x["namePrefix"] == expected["namePrefixUnchanged"]
    assert x["namePrefixSource"] == expected["namePrefixSourceUnchanged"]


def verify_legacy_import_time_date() -> None:
    meeting_in = json.loads((HERE / "legacy-import-time-date.meeting.json").read_text(encoding="utf-8"))
    expected = json.loads((HERE / "legacy-import-time-date.expected.json").read_text(encoding="utf-8"))
    tags = read_opus_tags(HERE / "legacy-import-time-date.opus")
    manifest = decode_chunk_set(tags, "CASSINI_PAYLOAD_")
    decode_chunk_set(tags, "CASSINI_TX_MAIN_PAYLOAD_")

    rebuilt = rebuild_meeting_json(manifest)
    assert rebuilt == meeting_in == expected["rebuiltMeetingJson"]

    x = manifest["x"]["codemyriad.io"]
    x_meeting = x["meeting"]
    assert x["namePrefixSource"] == "import-time" == expected["namePrefixSource"]
    assert "startedAt" not in x_meeting and "startedAtSource" not in x_meeting
    assert tags["DATE"] == expected["legacyDateTagPresent"]
    assert manifest["meeting"]["createdAtUtc"] == expected["manifestCreatedAtUtc"]
    assert "startedAt" not in manifest["meeting"] and "recordedAtLocal" not in manifest["meeting"]
    assert expected["legacySynthesizedDateExcluded"] is True
    assert expected["resolvedStartMs"] is None
    assert expected["inDateUnknownGroup"] is True
    assert "moments" not in x_meeting and "moments" not in rebuilt


def _fmt_hhmmss(ms: int) -> str:
    total_s = ms // 1000
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def render_markdown_export(meeting_json: dict, words: dict, date_line: str) -> str:
    """Reference S-5 Markdown exporter (vectors/export/MARKDOWN.md): excludes moments (D116)."""
    spk_names = {s["id"]: s["name"] or f"Speaker {i + 1}" for i, s in enumerate(meeting_json["speakers"])}
    seen_speakers: list[str] = []
    turns: list[tuple[str, int, list[str]]] = []
    for item in sorted(words["items"], key=lambda w: w["startMs"]):
        name = spk_names[item["speaker"]]
        if name not in seen_speakers:
            seen_speakers.append(name)
        text = " ".join(item["text"].split())
        if turns and turns[-1][0] == name:
            turns[-1][2].append(text)
        else:
            turns.append((name, item["startMs"], [text]))
    lines = [f"# {meeting_json['title']}", "", date_line, ""]
    if seen_speakers:
        lines.extend([f"Speakers: {', '.join(seen_speakers)}", ""])
    lines.extend(["## Transcript", ""])
    for idx, (name, start_ms, parts) in enumerate(turns):
        if idx:
            lines.append("")
        lines.append(f"**{name}** · {_fmt_hhmmss(start_ms)}")
        lines.append(" ".join(parts))
    notes = meeting_json.get("notes") or []
    if notes:
        lines.extend(["", "## Notes", ""])
        for note in sorted(notes, key=lambda n: n["atMs"]):
            lines.append(f"- {_fmt_hhmmss(note['atMs'])} {' '.join(note['text'].split())}")
    return "\n".join(lines) + "\n"


def apply_mark_moment(existing: list[dict], candidate: dict, *, dedupe_window_ms: int = 1000) -> tuple[bool, list[dict]]:
    """Reference D116 writer rule: skip if |existing.atMs - atMs| < 1000 ms, else insert sorted by atMs."""
    at_ms = candidate["atMs"]
    if any(abs(m["atMs"] - at_ms) < dedupe_window_ms for m in existing):
        return False, list(existing)
    merged = list(existing) + [dict(candidate)]
    merged.sort(key=lambda m: m["atMs"])
    return True, merged


def resolve_entry_point_at_ms(case: dict) -> int:
    """Reference D116 entry-point position rule."""
    src = case["source"]
    if src == "turnContextMenu":
        return case["turnFirstWordStartMs"]
    if src in ("playerBar", "shortcutPlayback"):
        return case["playheadMs"]
    if src == "recording":
        return case["recordingMs"]
    raise AssertionError(f"unknown source {src}")


def normalize_moment_on_read(moment: dict) -> tuple[str | None, bool]:
    """Reference D116 reader normalization: strip legacy iOS default labels, detect missing id."""
    raw_label = moment.get("label")
    label: str | None = None
    if isinstance(raw_label, str):
        trimmed = raw_label.strip()
        if trimmed and trimmed != "Marked moment" and not LEGACY_MOMENT_AT_RE.fullmatch(trimmed):
            label = trimmed
    raw_id = moment.get("id")
    needs_id = not (isinstance(raw_id, str) and len(raw_id) > 0)
    return label, needs_id


def remove_moment_by_id(existing: list[dict], remove_id: str) -> list[dict]:
    """Reference D116 remove rule: key by id."""
    return [m for m in existing if m.get("id") != remove_id]


def verify_marked_moments() -> None:
    meeting_in = json.loads((HERE / "marked-moments.meeting.json").read_text(encoding="utf-8"))
    expected = json.loads((HERE / "marked-moments.expected.json").read_text(encoding="utf-8"))
    tags = read_opus_tags(HERE / "marked-moments.opus")
    manifest = decode_chunk_set(tags, "CASSINI_PAYLOAD_")
    words = decode_chunk_set(tags, "CASSINI_TX_MAIN_PAYLOAD_")

    # Round-trip meeting.json -> .opus -> meeting.json
    rebuilt = rebuild_meeting_json(manifest)
    assert rebuilt == meeting_in == expected["rebuiltMeetingJson"]

    x = manifest["x"]["codemyriad.io"]
    x_meeting = x["meeting"]
    moments = x_meeting["moments"]
    assert "moments" not in x.get("passthrough", {})
    assert len(moments) == expected["momentsCount"]

    # Writers always emit a non-empty UUID id and omit label when none was given
    at_ms_list = [m["atMs"] for m in moments]
    for m in moments:
        assert isinstance(m.get("id"), str) and UUID_RE.fullmatch(m["id"]), m
        assert isinstance(m["atMs"], int) and not isinstance(m["atMs"], bool) and m["atMs"] >= 0
        if "label" in m:
            norm_label, _ = normalize_moment_on_read(m)
            assert norm_label == m["label"], f"writer emitted placeholder/empty label: {m}"
    assert at_ms_list == sorted(at_ms_list) == expected["momentsAtMsSorted"]
    for prev, cur in zip(at_ms_list, at_ms_list[1:]):
        assert cur - prev >= expected["dedupeWindowMs"]

    # Omitted label and unknown fields survive round-trip verbatim
    assert "label" not in moments[1]
    assert moments[2]["futureMeta"] == {"source": "ios"}

    # Legacy x["gocassini.com"].notes stays separate and untouched (D32)
    assert manifest["x"]["gocassini.com"]["notes"] == expected["legacyNotesUntouched"]

    # Golden Markdown export excludes moments while keeping legacy Notes
    md_path = HERE / expected["markdownGoldenFile"]
    golden_md = md_path.read_text(encoding="utf-8")
    rendered_md = render_markdown_export(
        rebuilt, words, "Tuesday 8 December 2026, 10:00 · under 1 min"
    )
    assert rendered_md == golden_md
    assert "## Notes" in golden_md and "Legacy note stays in gocassini.com" in golden_md
    for forbidden in ("Kickoff", "Action item", "## Marked moments", "## Moments"):
        assert forbidden not in golden_md, f"{forbidden!r} leaked into Markdown export"


def verify_marked_moments_passthrough() -> None:
    meeting_in = json.loads((HERE / "marked-moments-passthrough.meeting.json").read_text(encoding="utf-8"))
    expected = json.loads((HERE / "marked-moments-passthrough.expected.json").read_text(encoding="utf-8"))
    tags = read_opus_tags(HERE / "marked-moments-passthrough.opus")
    manifest = decode_chunk_set(tags, "CASSINI_PAYLOAD_")
    words = decode_chunk_set(tags, "CASSINI_TX_MAIN_PAYLOAD_")

    x = manifest["x"]["codemyriad.io"]
    # Starts from pre-D116 passthrough.moments (absent from x.meeting)
    assert "moments" not in x["meeting"]
    assert "moments" in x["passthrough"]
    assert x["passthrough"]["legacyAppKey"] == 42

    # Schema reader rule: x-schema.json must not reject passthrough.moments
    x_schema_path = HERE.parents[2] / "contract" / "library-v2" / "x-schema.json"
    if x_schema_path.is_file():
        x_schema = json.loads(x_schema_path.read_text(encoding="utf-8"))
        forbidden = x_schema["properties"]["passthrough"]["propertyNames"]["not"]["enum"]
        assert "moments" not in forbidden

    # Rebuild lifts passthrough.moments into meeting.json["moments"]
    rebuilt = rebuild_meeting_json(manifest)
    assert rebuilt == meeting_in == expected["rebuiltMeetingJson"]
    assert len(rebuilt["moments"]) == 3

    # Next D116 write migrates and normalizes moments into x.meeting and removes it from passthrough:
    # assigns injected deterministic UUID to missing id, omits placeholder "Marked moment" label,
    # preserves existing IDs and unknown fields.
    injected_ids = expected["injectedMomentIds"]
    assert len(injected_ids) == 1 and UUID_RE.fullmatch(injected_ids[0])
    migrated_x = rt_build.split_meeting_to_x(
        rebuilt,
        automatic_title="Mixed-version edit",
        moment_uuid_factory=iter(injected_ids).__next__,
    )
    assert migrated_x == expected["migratedX"]
    assert "moments" not in migrated_x.get("passthrough", {})
    assert migrated_x["passthrough"] == {"legacyAppKey": 42}

    migrated_moments = migrated_x["meeting"]["moments"]
    assert len(migrated_moments) == 3
    for m in migrated_moments:
        assert isinstance(m.get("id"), str) and UUID_RE.fullmatch(m["id"]), m
        if "label" in m:
            norm_label, _ = normalize_moment_on_read(m)
            assert norm_label == m["label"], f"migrated write emitted placeholder/empty label: {m}"
    assert migrated_moments[0] == {
        "id": injected_ids[0],
        "atMs": 1200,
        "futureMeta": {"origin": "legacy-ios"},
    }
    assert migrated_moments[1] == {
        "id": "10000000-0000-4000-8000-000000000010",
        "atMs": 6000,
    }
    assert migrated_moments[2] == {
        "id": "10000000-0000-4000-8000-000000000011",
        "atMs": 12000,
        "label": "Follow-up",
    }

    # Verify the migrated .opus file and assigned deterministic UUID survive another full round trip
    # without minting a new UUID or losing unknown fields.
    migrated_opus = rt_build.build_opus(
        meeting_json=rebuilt,
        words=words,
        manifest_speakers=manifest["speakers"],
        duration_ms=manifest["audio"]["durationMs"],
        created_at_utc=manifest["meeting"]["createdAtUtc"],
        date_tag=tags.get("DATE"),
        recorded_at_local=manifest["meeting"].get("recordedAtLocal"),
        manifest_started_at=manifest["meeting"].get("startedAt"),
        automatic_title="Mixed-version edit",
        moment_uuid_factory=iter(injected_ids).__next__,
    )
    rt_tags = read_opus_tags_bytes(migrated_opus, "migrated-passthrough.opus")
    rt_manifest = decode_chunk_set(rt_tags, "CASSINI_PAYLOAD_")
    assert rt_manifest["x"]["codemyriad.io"] == expected["migratedX"]

    rt_rebuilt = rebuild_meeting_json(rt_manifest)
    assert rt_rebuilt["moments"] == migrated_moments

    def _forbid_new_uuid() -> str:
        raise AssertionError("second round trip must preserve assigned UUID instead of minting a new one")

    second_x = rt_build.split_meeting_to_x(
        rt_rebuilt,
        automatic_title="Mixed-version edit",
        moment_uuid_factory=_forbid_new_uuid,
    )
    assert second_x == expected["migratedX"]
    assert len(remove_moment_by_id(rt_rebuilt["moments"], injected_ids[0])) == 2


def verify_mark_moment_rules() -> None:
    vec = json.loads((HERE / "mark-moment.json").read_text(encoding="utf-8"))
    window = vec["dedupeWindowMs"]
    assert window == 1000

    for case in vec["markCases"]:
        added, result = apply_mark_moment(case["existing"], case["insert"], dedupe_window_ms=window)
        assert added is case["expectedAdded"], case["name"]
        assert result == case["expectedMoments"], case["name"]

    for case in vec["entryPointCases"]:
        assert resolve_entry_point_at_ms(case) == case["expectedAtMs"], case["name"]

    for case in vec["readerNormalizationCases"]:
        label, needs_id = normalize_moment_on_read(case["input"])
        assert label == case["expectedLabel"], case["name"]
        assert needs_id is case["requiresIdAssignmentOnWrite"], case["name"]

    for case in vec["removeCases"]:
        assert remove_moment_by_id(case["existing"], case["removeId"]) == case["expectedMoments"], case["name"]


def verify_schema_offset_pattern() -> None:
    schema_path = HERE.parents[2] / "contract" / "meeting.schema.json"
    if schema_path.is_file():
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        assert schema["properties"]["startedAt"]["pattern"] == RFC3339_OFFSET_RE.pattern
    for bad in (
        "2026-11-23T14:36:00-00:00",
        "2026-11-23T14:36:00-12:01",
        "2026-11-23T14:36:00-13:00",
        "2026-11-23T14:36:00-14:59",
        "2026-11-23T14:36:00+14:01",
        "2026-11-23T14:36:00+14:59",
    ):
        assert not RFC3339_OFFSET_RE.fullmatch(bad), f"must reject {bad}"
    for good in (
        "2026-11-23T14:36:00Z",
        "2026-11-23T14:36:00+00:00",
        "2026-11-23T14:36:00-00:01",
        "2026-11-23T14:36:00-12:00",
        "2026-11-23T14:36:00+14:00",
    ):
        assert RFC3339_OFFSET_RE.fullmatch(good), f"must accept {good}"


def read_identity(tags: dict[str, str]) -> tuple[str, dict, dict]:
    """D124 reference selection for these v1 single-transcript fixtures."""
    for family in ("ZIRMETO_", "CASSINI_"):
        if tags.get(family + "FORMAT") != "org.cassini.portable-meeting/1":
            continue
        try:
            manifest = decode_chunk_set(tags, family + "PAYLOAD_")
            ref = manifest["transcripts"][0]["payloadRef"]
            prefix = family + "TX_MAIN_PAYLOAD_"
            if ref["prefix"] != prefix or ref["sha256"] != tags[prefix + "SHA256"]:
                continue
            if manifest["integrity"]["opusAudioSha256"] != tags[family + "AUDIO_OPUS_SHA256"]:
                continue
            words = decode_chunk_set(tags, prefix)
        except (KeyError, ValueError, AssertionError, OSError, EOFError):
            continue
        return family, manifest, words
    raise ValueError("No complete metadata family")


def verify_identity() -> None:
    old = read_opus_tags(HERE / "identity-legacy.opus")
    new = read_opus_tags(HERE / "identity-zirmeto.opus")
    assert not any(key.startswith("ZIRMETO_") for key in old)
    assert not any(key.startswith("CASSINI_") for key in new)
    legacy, original, words = read_identity(old)
    current, manifest, translated = read_identity(new)
    assert (legacy, current) == ("CASSINI_", "ZIRMETO_")
    assert words == translated
    assert [item["text"] for item in words["items"]] == ["Ciao, José!", "Bonjour, ça va ?"]
    # All other fields, including provenance, timestamps, ID and audio digest, survive.
    manifest["transcripts"][0]["payloadRef"]["prefix"] = "CASSINI_TX_MAIN_PAYLOAD_"
    assert manifest == original
    assert rebuild_meeting_json(manifest) == json.loads((HERE / "background-voice.meeting.json").read_bytes())

    edited = read_opus_tags(HERE / "identity-edited.opus")
    assert set(edited) == set(old)
    assert rt_build.strip_identity({current + "PRIVATE": "x", legacy.lower() + "unknown": "y",
                                    "ARTIST": "Sam"}) == {"ARTIST": "Sam"}
    family, updated, corrected = read_identity(edited)
    assert family == legacy
    assert updated["integrity"] == original["integrity"]
    assert updated["meeting"]["title"] == edited["TITLE"] == "Revised schedule"
    assert rebuild_meeting_json(updated)["title"] == "Revised schedule"
    assert [item["text"] for item in corrected["items"]] == ["Buongiorno, José!", "Bonjour, ça va ?"]

    # Different valid legacy text exposes accidental selection by comment order.
    other = read_opus_tags(HERE / "background-voice.opus")
    for mixed in (other | new, new | other):
        assert read_identity(mixed)[2] == words
    incomplete = new.copy()
    del incomplete["ZIRMETO_TX_MAIN_PAYLOAD_000"]
    assert read_identity(old | incomplete)[0] == legacy
    assert read_identity(old | new | {"ZIRMETO_PAYLOAD_SHA256": "0" * 64})[0] == legacy
    try:
        read_identity(incomplete | {"CASSINI_TX_MAIN_PAYLOAD_000": old["CASSINI_TX_MAIN_PAYLOAD_000"]})
    except ValueError:
        pass
    else:
        raise AssertionError("Reader spliced incompatible families")


def main() -> None:
    # Determinism: build.py must reproduce exact committed bytes
    rebuilt_files = rt_build.build_all()
    sha_manifest = json.loads((HERE / "SHA256.json").read_text(encoding="utf-8"))
    assert set(rebuilt_files) == set(sha_manifest)
    for name, expected_bytes in sorted(rebuilt_files.items()):
        actual_bytes = (HERE / name).read_bytes()
        assert actual_bytes == expected_bytes, f"{name} differs from build.py output"
        assert len(actual_bytes) == sha_manifest[name]["bytes"]
        assert hashlib.sha256(actual_bytes).hexdigest() == sha_manifest[name]["sha256"]

    verify_identity()
    verify_schema_offset_pattern()
    verify_received_summary()
    verify_background_voice()
    verify_user_started_at()
    verify_legacy_import_time_date()
    verify_marked_moments()
    verify_marked_moments_passthrough()
    verify_mark_moment_rules()
    print(
        "Verified D124 identity pair and legacy rewrite and 7 round-trip & behaviour vectors (D112: background-voice, user-started-at, "
        "legacy-import-time-date; D116: marked-moments + marked-moments.md, marked-moments-passthrough, "
        "mark-moment.json; D123: received-summary), strict Q17 offset bounds, byte-identical builds and SHA256 pins"
    )


if __name__ == "__main__":
    main()
