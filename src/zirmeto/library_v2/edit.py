# SPDX-License-Identifier: GPL-3.0-or-later
"""S-12 §6: edits are tag rewrites of the published file, committed through §7.

Keep unrelated raw fields and vendor bytes intact. Strip both generations,
including unknown tags, then rebuild one v1 family from the validated recording.
portable_writer.rewrite_tags() then rebuilds only the header pages:
OpusHead and every audio packet stay byte-identical, as do pre-skip, granules, EOS
and the playable sample count (G11, G17). Each stage is validated before it is
published (ogg.validate plus the format's digest and manifest checks).
"""

import os
import re
import struct
from copy import deepcopy
from pathlib import Path

from .. import library_schema, meeting_store, moments, portable
from ..portable_writer import MANIFEST_MIME, chunk_set, rewrite_tags
from ..strings import text
from . import journal, ogg, publish, xschema

CHUNK_TAGS = re.compile(r"(?:[0-9]+|MIME|ENCODING|CHUNK_COUNT|SHA256|RAW_BYTES|GZIP_BYTES)\Z")
MANIFEST_PREFIX = portable.MANIFEST_PREFIX


class FileAhead(ValueError):
    """The file's revision is above meeting.json's with no journal entry (§11 Q9 forbids it)."""


def header_packets(stream):
    """(OpusHead, OpusTags) packets, raw, within the format's 120 MB header bound."""
    stream.seek(0)
    packets, partial, total = [], bytearray(), 0
    while len(packets) < 2:
        header = stream.read(27)
        if len(header) != 27 or header[:4] != b"OggS":
            raise portable.NotOpus("not an Ogg stream")
        lacing = stream.read(header[26])
        payload = stream.read(sum(lacing))
        if len(lacing) != header[26] or len(payload) != sum(lacing):
            raise portable.Truncated("file ends inside the Opus header")
        total += 27 + len(lacing) + len(payload)
        if total > portable.MAX_HEADER:
            raise portable.ZirmetoError("the comment header is larger than 120 MB")
        offset = 0
        for size in lacing:
            partial += payload[offset : offset + size]
            offset += size
            if size < 255:
                packets.append(bytes(partial))
                partial.clear()
                if len(packets) == 2:
                    break
    return packets[0], packets[1]


def comment_fields(stream):
    """(vendor bytes, [raw field bytes]) of the OpusTags packet, exactly as stored."""
    _head, packet = header_packets(stream)
    if packet[:8] != b"OpusTags":
        raise portable.NotOpus("second packet is not OpusTags")
    try:
        (size,) = struct.unpack_from("<I", packet, 8)
        vendor = packet[12 : 12 + size]
        offset = 12 + size
        (count,) = struct.unpack_from("<I", packet, offset)
        offset += 4
        if count > portable.MAX_COMMENTS:
            raise portable.ZirmetoError("too many comments")
        fields = []
        for _ in range(count):
            (size,) = struct.unpack_from("<I", packet, offset)
            field = packet[offset + 4 : offset + 4 + size]
            if len(field) != size:
                raise struct.error("comment runs past the end of the header")
            fields.append(field)
            offset += 4 + size
    except struct.error as error:
        raise portable.NotOpus(f"malformed OpusTags header: {error}") from None
    return vendor, fields


def _name(field):
    return field.split(b"=", 1)[0].decode("ascii", "replace").upper()


def rewrite_fields(fields, live, replacements, chunk_prefixes=(MANIFEST_PREFIX,), *, manifest=None):
    """Rebuild only known v1 fields from the selected generation, preserving unrelated raw comments."""
    from ..portable_writer import HINT

    prefix = portable.WRITE_PREFIX
    keys = {
        "FORMAT",
        "PROFILE",
        "PAYLOAD_SCHEMA",
        "TRANSCRIPT_IDS",
        "TRANSCRIPT_DEFAULT",
        "MEETING_ID",
        "CREATED_AT",
        "RECORDED_AT_UTC",
        "SPEAKER_COUNT",
        "AUDIO_SAMPLE_RATE",
        "AUDIO_CHANNELS",
        "AUDIO_SAMPLE_COUNT",
        "AUDIO_DURATION_MS",
        "AUDIO_MATCH_POLICY",
        "AUDIO_OPUS_SHA256",
    }
    clean = [field for field in fields if not _name(field).startswith(portable.READ_PREFIXES)]
    tags = {prefix + key: live.tags[prefix + key] for key in sorted(keys) if prefix + key in live.tags}
    tags[prefix + "DECODE_HINT"] = HINT
    manifest = deepcopy(live.manifest) if manifest is None else manifest
    readable = manifest.get("readableTranscripts")
    refs = []
    if isinstance(readable, list):
        # Withdrawn variants may have only a dangling reference (fixture 026).
        kept = []
        for item in readable:
            ref = item.get("payloadRef") if isinstance(item, dict) else None
            if isinstance(ref, dict) and portable.complete_chunks(live.tags, ref):
                kept.append(item)
                refs.append(ref)
        manifest["readableTranscripts"] = kept
    for entry in live.transcripts:
        if entry.payload_ref.get("prefix") in chunk_prefixes:
            continue
        if entry.format == portable.WORDS_FORMAT:
            portable.load_body(live, entry.id)
        refs.append(entry.payload_ref)
    for ref in refs:
        if not portable.complete_chunks(live.tags, ref):
            raise ValueError("Incomplete transcript reference")
        start = ref["prefix"]
        for key in ("MIME", "ENCODING", "CHUNK_COUNT", "SHA256", "RAW_BYTES", "GZIP_BYTES"):
            if start + key in live.tags:
                tags[start + key] = live.tags[start + key]
        for i in range(ref["chunkCount"]):
            key = start + f"{i:03d}"
            tags[key] = live.tags[key]
    tags.update(replacements)
    tags.update(chunk_set(MANIFEST_PREFIX, manifest, MANIFEST_MIME)[0])
    return edited_fields(clean, tags, chunk_prefixes)


def edited_fields(fields, replacements, chunk_prefixes=(MANIFEST_PREFIX,)):
    """Drop the replaced names (case-insensitively) and whole replaced chunk sets; append the new ones."""
    replaced = {name.upper() for name in replacements}

    def dropped(name):
        return name in replaced or any(
            name.startswith(prefix) and CHUNK_TAGS.match(name[len(prefix) :]) for prefix in chunk_prefixes
        )

    kept = [field for field in fields if not dropped(_name(field))]
    return kept + [f"{name}={value}".encode() for name, value in replacements.items()]


def verify(path, *, digest=None):
    """Validate a staged Library file: G12 structure, digest, manifest, words and our x. Returns the digest."""
    ogg.validate_path(path)
    meeting = portable.read_meeting(str(path))
    if not meeting.is_readable:
        raise ValueError(f"Staged file is not a readable Zirmeto file: {meeting.reason}")
    check = portable.verify_audio(str(path), meeting)
    if check.state != portable.State.OK:
        raise ValueError(f"Staged audio does not verify: {check.reason}")
    if digest is not None and check.sha256 != digest:
        raise ValueError("Staged audio differs from the published audio")
    portable.load_words(meeting, meeting.default_transcript_id)
    x = meeting.manifest.get("x", {}).get(xschema.DOMAIN)
    if x is not None and not xschema.valid(x):
        raise ValueError('Staged x["codemyriad.io"] does not match its schema')
    return check.sha256


def display_title(meeting, automatic_title, untitled):
    """The title the Library shows (MAPPING.md): meeting.title, automaticTitle, a received file's
    original name stem, else the untitled string."""
    received = meeting.get("received")
    original = received.get("originalName") if isinstance(received, dict) else None
    stem = Path(original).stem if isinstance(original, str) else None
    for value in (meeting.get("title"), automatic_title, stem):
        if isinstance(value, str) and value.strip():
            return value
    return untitled


def rewrite(source, stage, fields, vendor):
    """Write `source` with a new comment vector to `stage` (new file, fsynced)."""
    with open(source, "rb") as audio, open(stage, "xb") as output:
        rewrite_tags(audio, output, fields, vendor=vendor)
        output.flush()
        os.fsync(output.fileno())


def edit_meeting(root, origin, session_id, changes, *, untitled=None):
    """Apply meeting.json member `changes` (title, titleSource, notes, ...) to the file and meeting.json.

    One journaled operation: a §6 tag rewrite, replaced in place, or renamed when
    the displayed title changed (§11 Q10). Returns the file name.
    """
    if set(changes) & {"id", "revision", "namePrefix", "namePrefixSource", "published"}:
        raise ValueError("Identity and revision members are not edits")
    untitled = untitled or text("library.untitled")
    layout = journal.Layout(Path(root).absolute())
    with journal.LibraryLock(layout):
        report = journal.replay(layout, identity=(origin, session_id))
        if report.blocks(origin, session_id):
            raise publish.PendingCommit("An earlier change to this meeting has not finished")
        session = layout.session(origin, session_id)
        if session.is_symlink():
            raise publish.Kept("The session folder is a link; it was kept")
        name = publish.find_file(layout, origin, session_id)
        if name is None:
            raise FileNotFoundError("The meeting's file is missing")
        path = layout.root / name
        live = portable.read_meeting(str(path))
        manifest = deepcopy(live.manifest)
        x_old = manifest["x"][xschema.DOMAIN]
        rebuilt = not (session.is_dir() and (session / "meeting.json").exists())
        if rebuilt:
            # No session folder, or no meeting.json: the file is complete on its own (§3).
            meeting = xschema.rebuild(x_old, manifest["x"].get(xschema.NOTES_DOMAIN), session_exists=session.is_dir())
        else:
            with meeting_store.LOCK:
                meeting = meeting_store.read_metadata(session)
            if x_old["revision"] > meeting["revision"]:
                raise FileAhead("The file is ahead of its session metadata")
        # meeting.json may run ahead of the file (§11 Q9): the file's own revision is what the
        # commit expects to find; both copies then move to one revision above either.
        base, new = meeting["revision"], max(meeting["revision"], x_old["revision"]) + 1
        changes = dict(changes)
        changes.update(moments.normalized_changes(dict(meeting, **changes)))  # D116 writer form
        updated = dict(meeting, **changes)
        library_schema.normalize_title(updated, x_old.get("automaticTitle"))
        updated["revision"] = new
        if not library_schema.valid(updated):
            raise ValueError("Invalid meeting metadata update")
        automatic = x_old.get("automaticTitle")
        old_display = manifest["meeting"]["title"]
        if {"title", "titleSource"} & set(changes):
            displayed = display_title(updated, automatic, untitled)
        else:
            displayed = old_display  # §11 Q6b/Q10: other edits never rename or re-localize
        extension = manifest["x"]
        extension[xschema.DOMAIN] = xschema.private_data(updated, origin=origin, automatic_title=automatic, base=x_old)
        xschema.sync_styles(
            extension[xschema.DOMAIN], [entry.id for entry in live.transcripts], live.default_transcript_id
        )
        notes = xschema.notes_domain(extension.get(xschema.NOTES_DOMAIN), updated.get("notes"))
        if notes:
            extension[xschema.NOTES_DOMAIN] = notes
        else:
            extension.pop(xschema.NOTES_DOMAIN, None)
        manifest["meeting"]["title"] = displayed
        if not xschema.valid(extension[xschema.DOMAIN]):
            raise ValueError('x["codemyriad.io"] does not match its schema')
        replacements = {"TITLE": displayed} if displayed != old_display else {}
        with open(path, "rb") as stream:
            vendor, fields = comment_fields(stream)
            digest = portable.compute_audio_digest(stream)["sha256"]
        fields = rewrite_fields(fields, live, replacements, manifest=manifest)

        def write_stage(stage):
            rewrite(path, stage, fields, vendor)
            verify(stage, digest=digest)

        spec = (
            dict(prefix=x_old["namePrefix"], title=displayed, untitled=untitled) if displayed != old_display else None
        )
        return publish.commit_edit(
            layout,
            origin=origin,
            session_id=session_id,
            old_name=name,
            base_revision=base,
            file_revision=x_old["revision"],
            new_revision=new,
            name=spec,
            meeting_update=(
                {k: v for k, v in updated.items() if k != "revision"} if rebuilt else {k: updated[k] for k in changes}
            ),
            meeting_rebuilt=rebuilt,
            write_stage=write_stage,
        )
