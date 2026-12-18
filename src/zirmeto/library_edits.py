# SPDX-License-Identifier: GPL-3.0-or-later
"""App metadata transactions using the shared S-12 journal and tag writer.

Lock order is Library -> meeting_store.LOCK. Nested writers on the same worker
reuse the transaction, rather than flocking a second descriptor and deadlocking.
Managed writes hold the Library flock; legacy writes use mutation() and its
stable per-meeting flock. Read-only/private-cache transactions create no files.
"""

import threading
from contextlib import contextmanager, suppress
from copy import deepcopy
from pathlib import Path

from . import moments
from .library_publication import root_for
from .library_v2 import edit, journal, publish, xschema
from .portable_writer import WORDS_MIME, chunk_set

_LOCAL = threading.local()


@contextmanager
def transaction(directory, *, repair=True):
    from .library_location import owned_directory
    from .meeting_store import LOCK, atomic_json, published_metadata

    original = Path(directory)

    def routed():
        with suppress(ValueError):
            return owned_directory(original)
        return original

    while True:
        directory = routed()
        root = root_for(directory)
        active = getattr(_LOCAL, "root", None)
        if root is None:
            with LOCK:
                yield
            return
        if root == active:
            with LOCK:
                yield
            return
        if active is not None:
            raise RuntimeError("A metadata transaction cannot edit two Libraries")
        layout = journal.Layout(root)
        with journal.LibraryLock(layout):
            # A queued editor may have waited behind a paired Library move.
            # Resolve again after acquiring the lock; never write the new root
            # while holding only the old Library's lock.
            directory = routed()
            if root_for(directory) != root:
                continue
            identity = journal.identity_of(directory)
            report = journal.replay(layout, identity=identity)
            if report.blocks(*identity):
                raise publish.PendingCommit("An earlier change to this meeting has not finished")
            _LOCAL.root = root
            try:
                with LOCK:
                    if repair and directory.is_dir() and not (directory / "meeting.json").exists():
                        metadata = published_metadata(directory)
                        if metadata is not None:
                            atomic_json(directory / "meeting.json", metadata)
                    yield
            finally:
                _LOCAL.root = None
            return


@contextmanager
def mutation(directory):
    """Whole metadata RMW: Library flock for v2, stable file flock for legacy.

    Read-only/private-cache transactions must not create metadata control files,
    or require a folder for an otherwise valid logical voice-store key.
    """
    from .meeting_store import metadata_transaction

    with transaction(directory):
        if getattr(_LOCAL, "root", None) is None:
            with metadata_transaction(directory):
                yield
        else:
            yield


def project_start(meeting, metadata):
    """MAPPING.md (D112 / L-87): project a set startedAt into the file, in place; returns tag changes.

    DATE and manifest meeting.startedAt carry it with the person's offset,
    recordedAtLocal its wall clock, and GNOME's D95 recordedAtUtc (and its
    mirror tag) the same instant in UTC. createdAtUtc, namePrefix and the file
    name never change.
    """
    from .meeting_time import user_start, utc, wall_clock

    value = user_start(metadata)
    if value is None:
        raise ValueError("A set date and time needs startedAt with startedAtSource user")
    instant = utc(value)
    meeting.update(startedAt=value, recordedAtLocal=wall_clock(value), recordedAtUtc=instant)
    return dict(DATE=value, CASSINI_RECORDED_AT_UTC=instant)


def commit_metadata(directory, current, changes, *, before_commit=None, words=None):
    """Commit one snapshot; caller holds transaction(directory).

    `words` is supplied only on completion/failure, not on every live snapshot.
    It contains original speaker IDs, preserving Undo. The current default body,
    other transcripts, arbitrary tags, foreign x and audio packets otherwise stay
    byte-identical. No app-side journal or commit ordering is implemented here.
    """
    from . import library, library_schema, portable
    from .strings import text

    root = root_for(directory)
    if root is None or _LOCAL.root != root:
        raise RuntimeError("Published edits require a Library transaction")
    if set(changes) & {"id", "revision", "namePrefix", "namePrefixSource", "published"}:
        raise ValueError("Identity and revision members are not edits")
    layout = journal.Layout(root)
    origin, identifier = journal.identity_of(directory)
    name = publish.find_file(layout, origin, identifier)
    if name is None:
        raise FileNotFoundError("The meeting's Zirmeto file is missing")
    path = root / name
    live = portable.read_meeting(str(path))
    manifest = deepcopy(live.manifest)
    if not live.is_readable or not manifest:
        raise ValueError("The meeting's Zirmeto file is damaged")
    ours = manifest.get("x", {}).get(xschema.DOMAIN)
    if not isinstance(ours, dict) or not xschema.valid(ours):
        raise ValueError("The meeting's private metadata is not editable")
    if ours["revision"] > current["revision"]:
        raise edit.FileAhead("The file is ahead of its session metadata")
    changes = deepcopy(changes)
    updated = dict(current, **changes, revision=max(current["revision"], ours["revision"]) + 1)
    library_schema.normalize_title(updated, ours.get("automaticTitle"))
    # D116: moments lifted from a pre-D116 passthrough get ids now, in meeting.json and the file alike.
    normalized = moments.normalized_changes(updated)
    changes.update(normalized)
    updated.update(normalized)
    updated["speakers"] = deepcopy(updated["speakers"])
    if not library_schema.valid(updated):
        raise ValueError("Invalid app-owned metadata update")
    automatic = ours.get("automaticTitle")
    previous_title = manifest["meeting"]["title"]
    displayed = (
        edit.display_title(updated, automatic, text("library.untitled"))
        if {"title", "titleSource"} & set(changes)
        else previous_title
    )
    extension = manifest["x"]
    xschema.sync_notes(extension, updated.get("notes"))
    manifest["meeting"]["title"] = displayed
    replacements, prefixes = {}, [edit.MANIFEST_PREFIX]
    if "startedAt" in changes:
        replacements.update(project_start(manifest["meeting"], updated))
    # D47 writes labels into the manifest. Merge history stays in x and
    # original body IDs remain available, with the resolved label on each ID.
    original_words = portable.load_words(live, live.default_transcript_id)
    if words is not None:
        if not isinstance(words, dict) or words.get("format") != portable.WORDS_FORMAT:
            raise ValueError("Invalid transcript snapshot")
        from .transcript import normalize_quote_items

        body = deepcopy(words)
        body["items"] = normalize_quote_items(body["items"])
        body["wordCount"] = len(body["items"])
        entry = next(item for item in manifest["transcripts"] if item["id"] == live.default_transcript_id)
        prefix = entry["payloadRef"]["prefix"]
        tags, reference = chunk_set(prefix, body, WORDS_MIME)
        replacements.update(tags)
        prefixes.append(prefix)
        entry.update(wordCount=body["wordCount"], payloadRef=reference)
        original_words = tuple(
            portable.Word(item["speaker"], item["startMs"], item["endMs"], item["text"]) for item in body["items"]
        )
    # A title, note, status or other unrelated edit cannot rename stored voices.
    entries = {item["id"]: item for item in manifest["speakers"]}
    changed_names = updated["speakers"] != current["speakers"]
    changed_merges = updated.get("speakerMerges", []) != current.get("speakerMerges", [])
    if words is not None or changed_names or changed_merges:
        from .speaker_merges import resolve_merges

        speakers = library._speakers(original_words, updated["speakers"], live)
        previous = {speaker["id"]: speaker for speaker in current["speakers"]}
        following = {speaker["id"]: speaker for speaker in updated["speakers"]}
        identifiers = entries.keys() | {speaker.id for speaker in speakers}
        before_mapping = resolve_merges(current.get("speakerMerges", []), identifiers)
        mapping = resolve_merges(updated.get("speakerMerges", []), identifiers)
        for speaker in speakers:
            old, new = previous.get(speaker.id, {}), following.get(speaker.id, {})
            name_changed = any(old.get(key) != new.get(key) for key in ("name", "provenance", "nameCleared"))
            produced = words is not None or speaker.id not in entries or name_changed
            if produced:
                original = speaker.name
            elif before_mapping.get(speaker.id, speaker.id) == speaker.id:
                original = entries[speaker.id]["label"]
            elif isinstance(new.get("label", old.get("label")), str):
                original = new["label"] if "label" in new else old["label"]
            else:
                # Old merged files without the optional label cannot recover
                # information their original writer did not retain.
                original = new.get("name") or speaker.name
            entry = following.setdefault(
                speaker.id,
                dict(id=speaker.id, name=None, provenance="unnamed", colourIndex=speaker.colour_index),
            )
            entry["label"] = original
            entries.setdefault(speaker.id, dict(id=speaker.id))["label"] = original
        updated["speakers"] = list(following.values())
        if updated["speakers"] != current["speakers"]:
            changes["speakers"] = updated["speakers"]
        labels = {speaker_id: entry["label"] for speaker_id, entry in entries.items()}
        for speaker_id, into in mapping.items():
            entries[speaker_id]["label"] = labels[into]
    if not library_schema.valid(updated):
        raise ValueError("Invalid speaker labels")
    portable_metadata = updated
    if words is None and "transcript" not in changes and updated["transcript"].get("replacingDefault") is True:
        # A rename or note during a retry commits alongside the saved words.
        # Its provisional status belongs only in the working meeting.json.
        saved = ours["meeting"]
        portable_metadata = dict(updated, **{key: saved[key] for key in ("transcript", "etaMinutes", "error")})
    extension[xschema.DOMAIN] = xschema.private_data(
        portable_metadata, origin=origin, automatic_title=automatic, base=ours
    )
    xschema.sync_styles(live, manifest, updated, changes, new_words=words is not None)
    if not xschema.valid(extension[xschema.DOMAIN]):
        raise ValueError("Invalid private Library metadata")
    manifest["speakers"] = list(entries.values())
    replacements["CASSINI_SPEAKER_COUNT"] = str(len(entries))
    if displayed != previous_title:
        replacements["TITLE"] = displayed
    with path.open("rb") as stream:
        vendor, fields = edit.comment_fields(stream)
        digest = portable.compute_audio_digest(stream)["sha256"]
    fields = edit.rewrite_fields(fields, live, replacements, chunk_prefixes=tuple(prefixes), manifest=manifest)

    def write_stage(stage):
        edit.rewrite(path, stage, fields, vendor)
        edit.verify(stage, digest=digest)
        if before_commit is not None:
            before_commit()  # The shared journal is still pre-publication here.

    if before_commit is not None:
        before_commit()
    publish.commit_edit(
        layout,
        origin=origin,
        session_id=identifier,
        old_name=name,
        base_revision=current["revision"],
        file_revision=ours["revision"],
        new_revision=updated["revision"],
        name=(
            dict(prefix=ours["namePrefix"], title=displayed, untitled=text("library.untitled"))
            if displayed != previous_title
            else None
        ),
        meeting_update=(
            {key: value for key, value in updated.items() if key != "revision"}
            if not (directory / "meeting.json").exists()
            else {key: updated[key] for key in changes}
        ),
        meeting_rebuilt=not (directory / "meeting.json").exists(),
        write_stage=write_stage,
    )
    return updated
