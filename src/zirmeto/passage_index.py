# SPDX-License-Identifier: GPL-3.0-or-later
"""Derived per-library passage generations on the search worker's private database."""

import hashlib
import json
import logging
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from heapq import nsmallest
from threading import Event, Lock

from .embedding_model import DECODED_FILES, MODEL_ID, REVISION, EmbeddingModel
from .model_download import ModelStore, metadata_path, model_directory
from .model_manifest import RECEIPT
from .passages import SPACE, chunks, cosines, embed_key, fuse
from .speaker_merges import resolve_merges

LOG = logging.getLogger(__name__)

DENSE_CANDIDATES = 32

SCHEMA = """
CREATE TABLE IF NOT EXISTS passage_generations(key TEXT PRIMARY KEY, generation TEXT, tokenized INTEGER);
CREATE TABLE IF NOT EXISTS passages(
    id INTEGER PRIMARY KEY, key TEXT, generation TEXT, ordinal INTEGER, speaker TEXT, turn_id INTEGER,
    positions TEXT, start INTEGER, end INTEGER, pending INTEGER, code BLOB CHECK(code IS NULL OR length(code)=256),
    UNIQUE(key, ordinal)
);
CREATE INDEX IF NOT EXISTS pending_passages ON passages(pending) WHERE pending=1;
CREATE VIRTUAL TABLE IF NOT EXISTS passage_text USING fts5(body);
CREATE TRIGGER IF NOT EXISTS evict_passage AFTER DELETE ON passages BEGIN
    DELETE FROM passage_text WHERE rowid=old.id;
END;
"""


@dataclass(frozen=True)
class PassageHit:
    recording_id: str
    ordinal: int
    source_speaker: str
    speaker: str
    turn_ids: tuple
    positions: tuple
    start_ms: int
    end_ms: int
    text: str
    score: Fraction
    key: str
    marked: str


def recorded_date(meeting):
    local = meeting.started_at_user or meeting.recorded_at_local
    if local:
        return local[:10]
    if meeting.started_at_ms is not None:
        start = datetime.fromtimestamp(meeting.started_at_ms / 1000, UTC)
        return (start + timedelta(minutes=meeting.recording_offset_minutes or 0)).date().isoformat()
    return None


class PassageIndex:
    def __init__(self, owner):
        self.owner = owner
        self.model = self.model_signature = None
        self.stopped = Event()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-embeddings")
        self.future = None
        self._queue_lock = Lock()
        self._query_key = self._query_future = None
        self._refresh_requested = False
        self.changed = None
        self.keys = {}
        self.source = {}
        self.speakers = {}

    def detect_model(self):
        path = model_directory(MODEL_ID, REVISION)
        try:
            stats = ((path / name).stat() for name in (*DECODED_FILES, metadata_path(path, RECEIPT).name))
            signature = tuple((st.st_ino, st.st_size, st.st_ctime_ns) for st in stats)
        except OSError:
            signature = None
        if signature != self.model_signature:
            if self.model is not None:
                self.model.cancel()
            self.model_signature, self.model = signature, None
            if signature:
                store = ModelStore(user_agent="CassiniTalk/local")
                try:
                    if store.installed(MODEL_ID, REVISION, expected_files=DECODED_FILES):
                        self.model = EmbeddingModel(path, self.stopped)
                except (ImportError, OSError, RuntimeError, ValueError):
                    LOG.exception("Local search tokenizer unavailable")

    def sync(self, meetings):
        self.detect_model()
        db = self.owner.db
        stored = {k: (g, bool(t)) for k, g, t in db.execute("SELECT * FROM passage_generations")}
        keys, sources, speakers = {}, {}, {}
        with db:
            for key in stored.keys() - meetings.keys():
                db.execute("DELETE FROM passages WHERE key=?", (key,))
                db.execute("DELETE FROM passage_generations WHERE key=?", (key,))
            for key, meeting in meetings.items():
                self.owner._check_cancelled()
                words = meeting.source_words if meeting.source_words is not None and meeting.words else meeting.words
                sources[key] = words
                speakers[key] = (
                    self.speakers[key]
                    if key in self.source and self.source[key] is words
                    else {w.speaker for w in words}
                )
                if not (digest := meeting.payload_sha256):
                    if key in self.keys and self.source[key] is words:
                        generation = self.keys[key]
                    else:
                        # Programmatically constructed snapshots have no serialized payload.
                        payload = [(w.speaker, w.start_ms, w.end_ms, w.text) for w in words]
                        generation = embed_key(hashlib.sha256(json.dumps(payload).encode()).hexdigest(), REVISION)
                else:
                    generation = embed_key(digest.lower(), REVISION)
                keys[key] = generation
                tokenized = self.model is not None
                if stored.get(key) == (generation, tokenized):
                    continue
                db.execute("DELETE FROM passages WHERE key=?", (key,))
                db.execute("INSERT OR REPLACE INTO passage_generations VALUES (?,?,?)", (key, generation, tokenized))
                for ordinal, p in enumerate(chunks(words, self.model.count if tokenized else None)):
                    self.owner._check_cancelled()
                    row = db.execute(
                        "INSERT INTO passages(key,generation,ordinal,speaker,turn_id,positions,start,end,pending) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            key,
                            generation,
                            ordinal,
                            p.speaker,
                            p.turn_id,
                            json.dumps(p.positions),
                            p.start_ms,
                            p.end_ms,
                            tokenized and p.dense,
                        ),
                    )
                    db.execute("INSERT INTO passage_text(rowid,body) VALUES (?,?)", (row.lastrowid, p.text))
        self.keys, self.source, self.speakers = keys, sources, speakers
        with self._queue_lock:
            if (
                self.model
                and not self.stopped.is_set()
                and (self.future is None or self.future.done())
                and db.execute("SELECT 1 FROM passages WHERE pending=1 LIMIT 1").fetchone()
            ):
                self.future = self.worker.submit(self.backfill, self.model)

    def backfill(self, model):
        from .inference_gate import suspended

        db = sqlite3.connect(self.owner.path)
        try:
            if self.stopped.is_set() or self.model is not model:
                return
            batch = list(
                db.execute(
                    "SELECT p.id,p.key,p.generation,p.ordinal,t.body FROM passages p "
                    "JOIN passage_text t ON t.rowid=p.id WHERE p.pending=1 LIMIT 32"
                )
            )
            if not batch:
                return
            while suspended():
                if self.stopped.wait(5) or self.model is not model:
                    return
            sequences = []
            token_count = 0
            for row in batch:
                ids = model.ids(row[-1])
                if sequences and token_count + len(ids) > 1024:
                    break
                sequences.append(ids)
                token_count += len(ids)
            batch = batch[: len(sequences)]
            codes = model.encode(sequences)
            if self.stopped.is_set() or self.model is not model:
                return
            if codes is None and not suspended():
                return
            if codes is not None:
                with db:
                    db.executemany(
                        "UPDATE passages SET code=?,pending=0 WHERE id=? AND key=? AND generation=? AND ordinal=? AND pending=1",
                        [(code, *row[:4]) for code, row in zip(codes, batch, strict=True)],
                    )
            # Queue one batch at a time so an outstanding query runs next.
            if db.execute("SELECT 1 FROM passages WHERE pending=1 LIMIT 1").fetchone():
                with self._queue_lock:
                    if not self.stopped.is_set() and self.model is model:
                        self.future = self.worker.submit(self.backfill, model)
            elif self.changed and not self.stopped.is_set():
                self.changed()
        except (OSError, sqlite3.Error, subprocess.SubprocessError, ValueError):
            LOG.exception("Passage embedding batch interrupted")
        finally:
            db.close()

    def _query_code(self, ids, defer):
        key = (self.model, tuple(ids))
        if self._query_key != key:
            if self._query_future is not None:
                self._query_future.cancel()
            self._query_key = key
            self._query_future = self.worker.submit(self.model.encode, [ids])
            self._refresh_requested = False
        future = self._query_future
        if not future.done() and defer:
            if self.changed and not self._refresh_requested:
                self._refresh_requested = True
                future.add_done_callback(self._query_finished)
            return None
        try:
            encoded = future.result()
        except (OSError, ValueError, subprocess.SubprocessError):
            LOG.exception("Query embedding unavailable")
            encoded = None
        if not encoded:
            self._query_key = None
        return encoded[0] if encoded else None

    def _query_finished(self, future):
        if not future.cancelled() and not self.stopped.is_set() and not future.exception() and future.result():
            self.changed()

    def speaker_map(self, key, meeting):
        known = {s.id for s in meeting.speakers} | self.speakers[key]
        known.update(s["id"] for s in meeting.metadata.get("speakers", []) if isinstance(s, dict) and "id" in s)
        return resolve_merges(meeting.metadata.get("speakerMerges"), known)

    def search(self, query, speaker, date_from, date_to, recording_id, allowed, speaker_name, limit, defer_query):
        query = query.strip(SPACE)
        if not query:
            return []
        eligible = {}
        for key, m in self.owner.current.items():
            if (
                recording_id is not None
                and m.id != recording_id
                or allowed is not None
                and key not in allowed
                or speaker is not None
                and speaker.get("recording_id") != m.id
            ):
                continue
            date = recorded_date(m)
            if (
                date_from is not None
                and (not date or date < date_from)
                or date_to is not None
                and (not date or date > date_to)
            ):
                continue
            merges = self.speaker_map(key, m)
            names = {s.id: s.name.casefold() for s in m.speakers}
            eligible[key] = (m.id, merges, m.background_speakers, names)
        if not eligible:
            return []
        db = self.owner.db
        query_code = None
        if (
            self.model
            and len(ids := self.model.ids(query, query=True)) <= 512
            and (
                self.future is not None
                and not self.future.done()
                or db.execute("SELECT 1 FROM passages WHERE code IS NOT NULL LIMIT 1").fetchone()
            )
        ):
            query_code = self._query_code(ids, defer_query or self.future is not None and not self.future.done())
        with db:
            db.execute("BEGIN")
            return self._rank(query, speaker, speaker_name, eligible, query_code, limit)

    def _rank(self, query, speaker, speaker_name, eligible, query_code, limit):
        db = self.owner.db
        lexical = {}
        if any(c.isalnum() for c in query):
            phrase = '"' + query.replace('"', '""') + '"'
            lexical = {
                i: (score, marked)
                for i, score, marked in db.execute(
                    "SELECT rowid,rank,highlight(passage_text,0,char(1),char(2)) FROM passage_text WHERE passage_text MATCH ?",
                    (phrase,),
                )
            }
        lex, dense, details = {}, {}, {}
        codes = bytearray()
        dense_ids = []

        def flush():
            if dense_ids:
                dense.update(zip(dense_ids, cosines(codes, query_code), strict=True))
                codes.clear()
                dense_ids.clear()

        if query_code is None:
            if not lexical:
                return []
            rows = db.execute(
                "SELECT id,key,generation,ordinal,speaker,NULL FROM passages JOIN passage_text ON id=passage_text.rowid "
                "WHERE passage_text MATCH ?",
                (phrase,),
            )
        else:
            rows = db.execute("SELECT id,key,generation,ordinal,speaker,code FROM passages")
        for row in rows:
            i, key, generation, ordinal, source, code = row
            if key not in eligible or generation != self.keys[key]:
                continue
            rid, merges, background, names = eligible[key]
            resolved = merges.get(source, source)
            if (
                resolved in background
                or speaker is not None
                and resolved != speaker.get("id")
                or speaker_name
                and names.get(resolved) != speaker_name.casefold()
            ):
                continue
            identity = (rid, ordinal, key)
            if i in lexical:
                lex[identity] = lexical[i][0]
            elif code is None or query_code is None:
                continue
            details[identity] = (i, source, resolved)
            if query_code is not None and code is not None:
                codes.extend(code)
                dense_ids.append(identity)
                if len(dense_ids) == 1024:
                    flush()
        flush()
        ranked = fuse(
            sorted(lex, key=lambda k: (lex[k], k)), nsmallest(DENSE_CANDIDATES, dense, key=lambda k: (-dense[k], k))
        )
        if limit is not None:
            ranked = ranked[: max(0, limit)]
        hits = []
        for offset in range(0, len(ranked), 500):
            batch = ranked[offset : offset + 500]
            ids = [details[identity][0] for identity, _score in batch]
            placeholders = ",".join("?" for _ in ids)
            payloads = {
                i: fields
                for i, *fields in db.execute(
                    f"SELECT id,turn_id,positions,start,end,body FROM passages JOIN passage_text ON passages.id=passage_text.rowid WHERE id IN ({placeholders})",
                    ids,
                )
            }
            for (rid, ordinal, key), score in batch:
                i, source, resolved = details[rid, ordinal, key]
                turn, positions, start, end, body = payloads[i]
                hits.append(
                    PassageHit(
                        rid,
                        ordinal,
                        source,
                        resolved,
                        (turn,),
                        tuple(json.loads(positions)),
                        start,
                        end,
                        body,
                        score,
                        key,
                        lexical.get(i, (None, body))[1],
                    )
                )
        return hits

    def stop(self):
        self.stopped.set()
        model = self.model
        if model is not None:
            model.cancel()

    def close(self):
        self.stop()
        with self._queue_lock:
            self.worker.shutdown(wait=False, cancel_futures=True)
