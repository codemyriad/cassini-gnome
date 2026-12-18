# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1120: a content-addressed cache of raw recogniser output per segment PCM.

`model.transcribe(samples)` is a pure function of the verified model, transcript style and the
exact float32 little-endian samples, so an entry is keyed on those alone, in
the shared `cassini.recognition-cache.v2` form (zirmeto-ux
HEAD-START-TRANSCRIPTION.md §4, D-1354): the key is the SHA-256 of
`format\nmodelIdentity\npcmF32Sha256\nsampleCount` plus LF and style for Cohere, and an entry holds the
recogniser's own segment-relative words in whole ms (`relativeWords`), text,
language and `sampleCount`, before any D55 placement, G11 clamping, D63
presence filtering or R71 fallback; those run after Stop on one codepath
whether or not a segment came from here.

Pure Python: the GTK-side queue merges and writes the file, the recognition
child reads it. Any other format (including v1) reads as empty (D51).
"""

import hashlib
import json
import os
import re
import stat
from pathlib import Path

FILE = ".recognition-cache.json"
JOURNAL_FILE = ".recognition-cache.jsonl"
FORMAT = "cassini.recognition-cache.v2"
MAX_BYTES = 16 * 1024 * 1024
MAX_SEGMENTS = 100000
MAX_WORDS = 10000
MAX_TEXT = 1024 * 1024
RATE = 16000
# HEAD-START §4.3: 24 h of 16 kHz samples; a raw word may end past its PCM (G11
# clamps that at finalization), but never past 24 h.
MAX_SAMPLE_COUNT = RATE * 86_400
MAX_RELATIVE_MS = 86_400_000
_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")


def present(directory) -> bool:
    """D121 (D-1411): a non-empty cache file or journal is kept recognition work.

    One `lstat` per name, no read or validation (the reader decides validity when a
    job starts). Worker threads only: the GTK side reads `Meeting.recognition_cache_kept`,
    which the background Library scan fills in (library._cache_kept).
    """
    for name in (FILE, JOURNAL_FILE):
        try:
            info = os.lstat(Path(directory) / name)
        except (OSError, ValueError):
            continue
        if stat.S_ISREG(info.st_mode) and info.st_size > 0:
            return True
    return False


def segment_key(model, pcm_sha256, sample_count, style=None):
    """HEAD-START §4.2: the 64-hex key of one segment for one model identity."""
    if not is_valid_model_identity(model):
        raise ValueError("invalid model identity")
    if not isinstance(pcm_sha256, str) or not _HEX64.match(pcm_sha256):
        raise ValueError("invalid pcmF32Sha256")
    if type(sample_count) is not int or not 1 <= sample_count <= MAX_SAMPLE_COUNT:
        raise ValueError("invalid sampleCount")
    preimage = f"{FORMAT}\n{model}\n{pcm_sha256}\n{sample_count}"
    if model.startswith("cohere-transcribe-2-"):
        if style not in ("clean", "verbatim"):
            raise ValueError("Invalid transcript style")
        preimage += "\n" + style
    elif style is not None:
        raise ValueError("Transcript style requires Cohere 2")
    return hashlib.sha256(preimage.encode("utf-8")).hexdigest()


def samples_key(model, samples, style=None):
    """The key of float32 little-endian samples (a NumPy array or raw bytes)."""
    raw = (
        samples if isinstance(samples, bytes | bytearray | memoryview) else samples.astype("<f4", copy=False).tobytes()
    )
    if len(raw) % 4:
        raise ValueError("float32 samples expected")
    return segment_key(model, hashlib.sha256(raw).hexdigest(), len(raw) // 4, style)


def whistle_identity(bundle):
    """Whistle's identity is its verified bundle pin set (weights, library, wrapper)."""
    try:
        pins = (Path(bundle) / "pins.json").read_bytes()
    except OSError:
        return None
    return "whistle@" + hashlib.sha256(pins).hexdigest()


def parakeet_identity(model_tag, runtime_pins):
    """Parakeet's identity is its checkpoint plus the pinned Sherpa/ONNX Runtime binaries.

    A runtime upgrade (decoding, timestamps, INT8 kernels) can change the output
    of the same checkpoint, so the hash of `sherpa-pins.json` is part of it.
    """
    try:
        pins = Path(runtime_pins).read_bytes()
    except OSError:
        return None
    return f"{model_tag}+sherpa@{hashlib.sha256(pins).hexdigest()}"


def cohere_identity(model_tag, runtime_id):
    """Cohere Transcribe 2 Nano's cache identity: checkpoint tag plus transcribe.cpp binary identity."""
    if not isinstance(model_tag, str) or not model_tag or not isinstance(runtime_id, str) or not runtime_id:
        return None
    return f"{model_tag}+transcribe@{runtime_id}"


def is_valid_model_identity(model_identity):
    if not isinstance(model_identity, str) or not model_identity:
        return False
    if any(ch in model_identity for ch in ("\n", "\r", "\0")):
        return False
    try:
        return len(model_identity.encode("utf-8")) <= 256
    except UnicodeError:
        return False


def _utf8_str(value, max_len):
    if not isinstance(value, str) or len(value) > max_len:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _ms(value):
    return type(value) is int and 0 <= value <= MAX_RELATIVE_MS


def valid_entry(key, entry):
    """HEAD-START §4.3 entry validity; `lookup` also matches the expected sample count."""
    if not isinstance(key, str) or not _HEX64.match(key) or not isinstance(entry, dict):
        return False
    count, text, language, words = (entry.get(k) for k in ("sampleCount", "text", "language", "relativeWords"))
    if type(count) is not int or not 1 <= count <= MAX_SAMPLE_COUNT:
        return False
    if not _utf8_str(text, MAX_TEXT):
        return False
    if not language or not _utf8_str(language, 32) or len(language.encode("utf-8")) > 32:
        return False
    if not isinstance(words, list) or len(words) > MAX_WORDS:
        return False
    return all(
        isinstance(word, dict)
        and _ms(word.get("startMs"))
        and _ms(word.get("endMs"))
        and word["startMs"] <= word["endMs"]
        and _utf8_str(word.get("text"), MAX_TEXT)
        and bool(word["text"])
        for word in words
    )


def lookup(entries, key, sample_count):
    """The valid entry stored under `key` for exactly `sample_count` samples, else None."""
    found = entries.get(key) if key is not None else None
    if found is None or not valid_entry(key, found) or found["sampleCount"] != sample_count:
        return None
    return found


def entry(result, sample_count):
    """HEAD-START §4.3: the cacheable form of one `model.transcribe` result.

    Segment-relative seconds become whole ms with round-to-nearest-even (monotonic,
    so a valid word never ends before it starts). A word without text is no word
    (it is never written). Output §4.3 forbids (a negative start, an end before
    the start or past 24 h) is kept as it is, so the entry fails `valid_entry`:
    the placement still clamps and uses it, but it is never offered for reuse.
    """
    words = []
    for word in result.get("words", []):
        text = word.get("word", word.get("text", ""))
        if not isinstance(text, str) or not text.strip():
            continue
        words.append(
            dict(startMs=round(float(word["start"]) * 1000), endMs=round(float(word["end"]) * 1000), text=text)
        )
    return dict(
        sampleCount=sample_count,
        text=result["text"],
        language=result.get("language") or "und",
        relativeWords=words,
    )


def _reject_constant(name):
    raise ValueError("non-finite JSON number: " + name)


def parse(raw, model):
    """The valid segments of a cache file for exactly this model, else {}."""
    if not isinstance(model, str) or not model or len(raw) > MAX_BYTES:
        return {}
    try:
        value = json.loads(raw, parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return {}
    if not isinstance(value, dict) or value.get("format") != FORMAT or value.get("model") != model:
        return {}
    segments = value.get("segments")
    if not isinstance(segments, dict) or len(segments) > MAX_SEGMENTS:
        return {}
    return {key: item for key, item in segments.items() if valid_entry(key, item)}


def _compact_json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def entry_wire_bytes(key, value):
    """Compact UTF-8 byte cost of one `key:value,` pair inside `document(...)[segments]`."""
    return len(_compact_json(key)) + 1 + len(_compact_json(value)) + 1


class CacheBudget:
    """O(1)-per-segment tracker enforcing `MAX_BYTES` and `MAX_SEGMENTS` on `.recognition-cache.json`."""

    def __init__(self, model, entries, *, max_bytes=MAX_BYTES, max_segments=MAX_SEGMENTS):
        self.model = model
        self.entries = entries
        self.max_bytes = max_bytes
        self.max_segments = max_segments
        # +1 accounts for atomic_json's trailing newline.
        self.used_bytes = len(_compact_json(document(model, entries))) + 1

    def try_add(self, key, value):
        if not valid_entry(key, value):
            return False
        new_cost = entry_wire_bytes(key, value)
        if key in self.entries:
            old_cost = entry_wire_bytes(key, self.entries[key])
            if self.used_bytes - old_cost + new_cost > self.max_bytes:
                return False
            self.entries[key] = value
            self.used_bytes += new_cost - old_cost
            return True
        if len(self.entries) >= self.max_segments:
            return False
        if self.used_bytes + new_cost > self.max_bytes:
            return False
        self.entries[key] = value
        self.used_bytes += new_cost
        return True


def parse_journal(raw, model):
    """Replay valid lines from an append-only `.recognition-cache.jsonl` for `model`."""
    if not isinstance(model, str) or not model or len(raw) > MAX_BYTES:
        return {}
    out = {}
    for line in raw.splitlines():
        if not line:
            continue
        try:
            item = json.loads(line, parse_constant=_reject_constant)
        except (ValueError, UnicodeDecodeError, RecursionError):
            continue
        if not isinstance(item, dict) or item.get("format") != FORMAT or item.get("model") != model:
            continue
        key, value = item.get("key"), item.get("entry")
        if valid_entry(key, value) and (key in out or len(out) < MAX_SEGMENTS):
            out[key] = value
    return out


def append_journal_entry(directory, model, key, value, *, max_bytes=MAX_BYTES):
    """Append one validated cache entry to `.recognition-cache.jsonl` in O(1) without following symlinks."""
    if not is_valid_model_identity(model) or not valid_entry(key, value):
        return False
    line = _compact_json(dict(format=FORMAT, model=model, key=key, entry=value)) + b"\n"
    try:
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return False
    fd = None
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        fd = os.open(JOURNAL_FILE, flags, 0o600, dir_fd=dir_fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size + len(line) > max_bytes:
            return False
        view = memoryview(line)
        written = 0
        while written < len(line):
            n = os.write(fd, view[written:])
            if n <= 0:
                return False
            written += n
        return True
    except OSError:
        return False
    finally:
        if fd is not None:
            os.close(fd)
        os.close(dir_fd)


def remove_journal(directory):
    """Remove `.recognition-cache.jsonl` in `directory` if present (best effort)."""
    try:
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return
    try:
        os.unlink(JOURNAL_FILE, dir_fd=dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def read(path, model):
    """Read `path` (plus sibling journal when reading `.recognition-cache.json`) without following links."""
    from .library_files import regular

    if not isinstance(path, str | os.PathLike) or not str(path) or not isinstance(model, str) or not model:
        return {}
    target = Path(path)
    try:
        descriptor = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return {}
    entries = {}
    try:
        try:
            with regular(descriptor, target.name) as (stream, _info):
                raw = stream.read(MAX_BYTES + 1)
            entries = parse(raw, model)
        except (OSError, ValueError):
            entries = {}
        if target.name == FILE:
            try:
                with regular(descriptor, JOURNAL_FILE) as (jstream, _jinfo):
                    jraw = jstream.read(MAX_BYTES + 1)
                for key, item in parse_journal(jraw, model).items():
                    if key in entries or len(entries) < MAX_SEGMENTS:
                        entries[key] = item
            except (OSError, ValueError):
                pass
    finally:
        os.close(descriptor)
    return entries


def document(model, segments):
    return dict(format=FORMAT, model=model, segments=segments)
