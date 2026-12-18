# SPDX-License-Identifier: GPL-3.0-or-later
"""x["codemyriad.io"] (schema 1): the vendored x-schema.json and the MAPPING.md split.

valid() checks a value against x-schema.json without a runtime dependency. Its
`$ref`s point into ../meeting.schema.json and are checked by library_schema.valid,
the app's validator for that schema; the extra vocabulary x-schema.json itself
uses ($ref, propertyNames, dependentRequired, minItems) is handled here. Unknown
keywords fail closed, as in library_schema.
"""

import json
import re
from copy import deepcopy
from pathlib import Path

from .. import library_schema, moments

SCHEMA = json.loads(Path(__file__).with_name("x-schema.json").read_text())
MEETING_SCHEMA = library_schema.SCHEMA
DOMAIN = "codemyriad.io"
NOTES_DOMAIN = "gocassini.com"
# x.meeting holds exactly these meeting.json members (MAPPING.md); the x top level
# holds id/revision/namePrefix/namePrefixSource, notes live in x["gocassini.com"],
# `published` is session-local, and every other member goes to passthrough.
MEETING_KEYS = (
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
)
TOP_KEYS = ("id", "revision", "notes", "namePrefix", "namePrefixSource", "published")
EXTRA = {"$ref", "propertyNames", "dependentRequired", "minItems", "examples"}


def _pointer(reference):
    document, _, pointer = reference.partition("#")
    if document != "../meeting.schema.json":
        raise ValueError("unsupported-schema-ref")
    value = MEETING_SCHEMA
    for part in filter(None, pointer.split("/")):
        value = value[int(part)] if isinstance(value, list) else value[part.replace("~1", "/").replace("~0", "~")]
    return value


def valid(value, schema=SCHEMA):
    if set(schema) - library_schema.KEYWORDS - EXTRA:
        raise ValueError("unsupported-schema-keyword")
    if "$ref" in schema and not library_schema.valid(value, _pointer(schema["$ref"])):
        return False
    if isinstance(value, dict):
        extra = schema.get("additionalProperties")
        if isinstance(extra, dict) and any(
            not valid(item, extra) for key, item in value.items() if key not in schema.get("properties", {})
        ):
            return False
        names = schema.get("propertyNames")
        if names is not None and not all(valid(key, names) for key in value):
            return False
        for key, needed in schema.get("dependentRequired", {}).items():
            if key in value and not set(needed) <= value.keys():
                return False
    if isinstance(value, list) and len(value) < schema.get("minItems", 0):
        return False
    plain = {k: v for k, v in schema.items() if k not in EXTRA}
    nested = ("properties", "items", "allOf", "oneOf", "not", "if", "then", "else")
    if not any(k in plain for k in nested):
        return library_schema.valid(value, plain)
    # library_schema recurses with its own vocabulary only, so recurse here for x-schema children.
    shallow = {k: v for k, v in plain.items() if k not in nested}
    if not library_schema.valid(value, shallow):
        return False
    if isinstance(value, dict):
        for key, child in plain.get("properties", {}).items():
            if key in value and not valid(value[key], child):
                return False
    if isinstance(value, list) and "items" in plain and not all(valid(item, plain["items"]) for item in value):
        return False
    if not all(valid(value, child) for child in plain.get("allOf", ())):
        return False
    if "oneOf" in plain and sum(valid(value, child) for child in plain["oneOf"]) != 1:
        return False
    if "not" in plain and valid(value, plain["not"]):
        return False
    if "if" in plain:
        branch = "then" if valid(value, plain["if"]) else "else"
        if branch in plain and not valid(value, plain[branch]):
            return False
    return True


def _object(value):
    return value if isinstance(value, dict) else {}


def _library(extension):
    value = _object(extension.get(DOMAIN))
    return value if type(value.get("schema")) is int and value["schema"] == 1 else {}


def _writing(container):
    return _object(_object(container.get("recordingDetails")).get("writingDown"))


def _style_source(extension):
    native = _library(extension)
    meeting = _object(native.get("meeting"))
    shared = _object(extension.get(NOTES_DOMAIN))
    portable = "writingDown" not in _object(meeting.get("recordingDetails")) and "transcriptStylePayloads" in shared
    return (shared, _writing(shared)) if portable else (native, _writing(meeting))


def read_styles(extension, default_id, payloads, *, require_binding=False):
    """Resolve all D127 styles before changing the default or the words."""
    domain, writing = _style_source(extension)
    versions = _object(domain.get("transcriptStyles"))
    bindings = _object(domain.get("transcriptStylePayloads"))
    bound = require_binding or "transcriptStylePayloads" in domain or "transcriptId" in writing
    result = {}
    for key, digest in payloads.items():
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            continue
        if bound and bindings.get(key) != digest:
            continue
        if key == default_id:
            if bound and writing.get("transcriptId") != key:
                continue
            value = writing.get("transcriptStyle")  # never fall back to a stale map
        else:
            value = versions.get(key)
        if value in ("clean", "verbatim"):
            result[key] = value
    return result


def _embedded_styles(embedded, *, empty_result=False):
    extension = _object((embedded.manifest or {}).get("x"))
    if DOMAIN in extension:
        native = _library(extension)
        if not valid(native):
            # A broken native record cannot authorize a fallback to stale
            # shared facts. A future schema is entirely opaque.
            if empty_result or "writingDown" in _object(_object(native.get("meeting")).get("recordingDetails")):
                return {}
            extension = {NOTES_DOMAIN: extension.get(NOTES_DOMAIN)}
        elif empty_result and native["meeting"]["transcript"]["status"] != "done":
            return {}
    payloads = {entry.id: entry.payload_ref.get("sha256") for entry in embedded.transcripts}
    return read_styles(extension, embedded.default_transcript_id, payloads, require_binding=empty_result)


def embedded_style(embedded, selected_id, *, empty_result=False):
    """Only a bound D127 style on a completed result can distinguish silence from a D12 placeholder."""
    return _embedded_styles(embedded, empty_result=empty_result).get(selected_id)


def selected_style(meeting):
    """Details and resolved exports must follow the actual source of these words."""
    metadata = _object(meeting.metadata)
    reference = _object(_object(metadata.get("transcript")).get("reference"))
    if getattr(meeting, "published_file", None) or (
        meeting.origin == "received"
        and (reference.get("kind") == "embedded" or getattr(meeting, "embedded_transcript", False))
    ):
        value = getattr(meeting, "embedded_style", None)
    else:
        value = _writing(metadata).get("transcriptStyle")
    return value if value in ("clean", "verbatim") else None


def resolved_share_styles(domain, digest, style):
    """A share has one new body, no Library identity and no surviving alternate IDs."""
    write_styles({NOTES_DOMAIN: domain}, "words", {"words": digest}, {"words": style})


def write_styles(extension, default_id, payloads, styles):
    """Write onto a staged copy. A Received session alone supplies no native run facts."""
    native = _library(extension)
    meeting = _object(native.get("meeting"))
    shared = _object(extension.get(NOTES_DOMAIN))
    local = "writingDown" in _object(meeting.get("recordingDetails"))
    styles = {
        key: value
        for key, value in styles.items()
        if isinstance(payloads.get(key), str)
        and re.fullmatch("[0-9a-f]{64}", payloads[key])
        and value in ("clean", "verbatim")
    }
    if not local and NOTES_DOMAIN in extension and not isinstance(extension[NOTES_DOMAIN], dict):
        # No safe destination for new facts. Prune the old fallback map so
        # an unstyled replacement cannot inherit an alternate's prior style.
        old = _object(native.pop("transcriptStyles", None))
        bound = "transcriptStylePayloads" in native
        native.pop("transcriptStylePayloads", None)
        kept = {key: value for key, value in styles.items() if key != default_id and old.get(key) == value}
        if kept:
            native["transcriptStyles"] = kept
            if bound:
                native["transcriptStylePayloads"] = {key: payloads[key] for key in kept}
        return
    for domain, container in ((native, meeting), (shared, shared)):
        domain.pop("transcriptStyles", None)
        domain.pop("transcriptStylePayloads", None)
        writing = _writing(container)
        if "transcriptStyle" in writing or "transcriptId" in writing:
            writing.pop("transcriptStyle", None)
            writing.pop("transcriptId", None)
            if not writing:
                del container["recordingDetails"]["writingDown"]
                if not container["recordingDetails"]:
                    del container["recordingDetails"]
    domain, container = (native, meeting) if local else (shared, shared)
    details = container.get("recordingDetails", {})
    if not isinstance(details, dict) or not isinstance(details.get("writingDown", {}), dict):
        # An unknown container cannot hold the default's id and style.
        # Do not publish a binding without the pair or lose other versions.
        styles.pop(default_id, None)
    if styles:
        domain["transcriptStylePayloads"] = {key: payloads[key] for key in styles}
        if len(payloads) > 1:
            domain["transcriptStyles"] = styles
        if default_id in styles:
            writing = container.setdefault("recordingDetails", {}).setdefault("writingDown", {})
            writing.update(transcriptId=default_id, transcriptStyle=styles[default_id])
    if shared:
        extension[NOTES_DOMAIN] = shared
    elif extension.get(NOTES_DOMAIN) == {}:
        del extension[NOTES_DOMAIN]


def sync_edited_meeting(live, manifest, updated, changes, *, origin, new_words=False):
    """Stage the meeting metadata and its styles for either journaled writer."""
    base = manifest["x"][DOMAIN]
    portable_metadata = updated
    if not new_words and "transcript" not in changes and updated["transcript"].get("replacingDefault") is True:
        # A rename or note during a retry commits alongside the saved words.
        # Its provisional status belongs only in the working meeting.json.
        saved = base["meeting"]
        portable_metadata = dict(updated, **{key: saved[key] for key in ("transcript", "etaMinutes", "error")})
    manifest["x"][DOMAIN] = private_data(
        portable_metadata, origin=origin, automatic_title=base.get("automaticTitle"), base=base
    )
    sync_styles(live, manifest, updated, changes, new_words=new_words)


def sync_styles(live, manifest, updated, changes, *, new_words=False):
    """Use only the completed attempt for new words and keep the sidecar in the same commit."""
    from ..portable_context import empty_word_transcripts

    styles = _embedded_styles(live)
    domain, _ = _style_source(_object(live.manifest.get("x")))
    default = live.default_transcript_id
    prior = live.manifest["x"][DOMAIN]["meeting"]["transcript"]
    committed = manifest["x"][DOMAIN]["meeting"]["transcript"]
    unfinished = ("none", "queued", "running", "failed")
    if styles and "transcriptStylePayloads" not in domain:
        # A rename must not turn old, unbound labels into proof of a job.
        if empty_word_transcripts(live):
            if not new_words:
                return
            styles.clear()
    elif (
        not new_words
        and default in styles
        and (prior["status"] in unfinished or committed["status"] in unfinished)
        and empty_word_transcripts(live)
    ):
        # An edit can publish an unfinished job over a saved empty body or
        # carry an old placeholder. Neither can prove a completed default.
        styles.pop(default)
    if new_words:
        styles.pop(default, None)
        if updated["transcript"]["status"] == "done" and (style := _writing(changes).get("transcriptStyle")):
            styles[default] = style
    payloads = {entry["id"]: entry["payloadRef"]["sha256"] for entry in manifest["transcripts"]}
    write_styles(manifest["x"], default, payloads, styles)
    details = manifest["x"][DOMAIN]["meeting"].get("recordingDetails")
    if details is not None and updated.get("recordingDetails") != details:
        changes["recordingDetails"] = updated["recordingDetails"] = details


def private_data(meeting, *, origin, automatic_title, tracks=None, base=None):
    """x["codemyriad.io"] for one meeting.json value (MAPPING.md writer split).

    `base` is the existing object, whose members this writer does not know are
    carried forward unchanged (format: Extensibility).
    """
    meeting = dict(meeting)
    library_schema.normalize_title(meeting, automatic_title)
    if "moments" in meeting:
        # D116: writer form in the file; callers fold the same normalized_changes into meeting.json first.
        meeting = dict(meeting, **moments.normalized_changes(meeting))
    x = deepcopy(base) if isinstance(base, dict) else {}
    for key in ("namePrefixSource", "passthrough", "tracks"):
        x.pop(key, None)
    x.update(
        schema=1,
        sessionId=meeting["id"],
        origin=origin,
        namePrefix=meeting["namePrefix"],
        revision=meeting["revision"],
        meeting={key: deepcopy(meeting[key]) for key in MEETING_KEYS if key in meeting},
        automaticTitle=automatic_title,
    )
    if "namePrefixSource" in meeting:
        x["namePrefixSource"] = meeting["namePrefixSource"]
    passthrough = {k: deepcopy(v) for k, v in meeting.items() if k not in MEETING_KEYS and k not in TOP_KEYS}
    if passthrough:
        x["passthrough"] = passthrough
    if tracks is not None:
        x["tracks"] = deepcopy(tracks)
    elif isinstance(base, dict) and "tracks" in base:
        x["tracks"] = deepcopy(base["tracks"])
    return x


def notes_domain(base, notes):
    """x["gocassini.com"] with `notes` (absent when empty); its other members carried forward."""
    domain = deepcopy(base) if isinstance(base, dict) else {}
    if notes:
        domain["notes"] = deepcopy(list(notes))
    else:
        domain.pop("notes", None)
    return domain


def sync_notes(extension, notes):
    """Keep unknown private values on unrelated edits. Never overwrite them with a notes object."""
    if NOTES_DOMAIN in extension and not isinstance(extension[NOTES_DOMAIN], dict):
        if notes:
            raise ValueError("Invalid shared notes metadata")
        return
    domain = notes_domain(extension.get(NOTES_DOMAIN), notes)
    if domain:
        extension[NOTES_DOMAIN] = domain
    else:
        extension.pop(NOTES_DOMAIN, None)


def rebuild(x, notes_owner=None, *, session_exists=True):
    """meeting.json from a file's x (MAPPING.md "Rebuilding meeting.json from a file")."""
    notes = (notes_owner or {}).get("notes") if isinstance(notes_owner, dict) else None
    value = dict(id=x["sessionId"], revision=x["revision"], namePrefix=x["namePrefix"], notes=deepcopy(notes or []))
    if x["meeting"].keys() & x.get("passthrough", {}).keys():
        raise ValueError("Duplicate private meeting member")
    value.update(deepcopy(x["meeting"]))
    value.update(deepcopy(x.get("passthrough", {})))
    library_schema.normalize_title(value, x.get("automaticTitle"))
    if "namePrefixSource" in x:
        value["namePrefixSource"] = x["namePrefixSource"]
    if session_exists:
        value["published"] = True
    return value
