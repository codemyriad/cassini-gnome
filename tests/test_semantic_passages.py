# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise GNOME's retrieval code against the pinned D119 oracle and real SQLite FTS5."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from cassini_talk.library import LibrarySnapshot, LibrarySpeaker, Meeting
from cassini_talk.passages import chunks, cosines, embed_key, quantize
from cassini_talk.portable import Word
from cassini_talk.search_index import SearchIndex

DATA = json.loads((Path(__file__).parents[1] / "ux/semantic-search/cases.json").read_text())


@pytest.mark.parametrize("case", DATA["chunking"], ids=lambda case: case["name"])
def test_chunk_vectors(case):
    words = [Word(w["speaker"], w["startMs"], w["endMs"], w["text"]) for w in case["items"] or ()]

    def count(value):
        return 2 + case["prefixCost"] + sum(case["wordCosts"].get(w, 1) for w in value.split(" "))

    assert [
        dict(
            speaker=p.speaker,
            positions=list(p.positions),
            turns=[p.turn_id],
            text=p.text,
            start=p.start_ms,
            end=p.end_ms,
            dense=p.dense,
        )
        for p in chunks(words, count)
    ] == case["expected"]


def test_representation_cosine_and_generation_vectors():
    pytest.importorskip("numpy")
    for case in DATA["vectors"]:
        values = [0.0] * 768
        for index, value in case["input"].items():
            values[int(index)] = value
        code = quantize(values)
        assert ({str(i): n for i, n in enumerate(memoryview(code).cast("b")) if n} if code else None) == case["codes"]
    for case in DATA["cosines"]:
        a, b = (bytes(x % 256 for x, n in case[key] for _ in range(n)) for key in ("a", "b"))
        assert cosines(a, b)[0] == pytest.approx(case["score"], rel=0, abs=1e-12)
    for case in DATA["keys"]:
        assert embed_key(*case["fields"]) == case["digest"]


class Model:
    def cancel(self):
        pass

    def count(self, _text):
        return 3

    def ids(self, _text, *, query=False):
        return [2, 3, 1]

    def encode(self, sequences):
        return [bytes([127]) + bytes(255)] * len(sequences)


def test_all_query_vectors(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    index = SearchIndex(tmp_path / "lib", tmp_path / "cache")
    passages = index.passages
    monkeypatch.setattr(passages, "detect_model", lambda: None)
    monkeypatch.setattr(passages, "backfill", lambda _: None)
    passages.model = Model()
    try:
        # The oracle assigns dates to individual rows, including two distinct
        # dates for b. Give each fixture row a collection key with its own date.
        fixtures = []
        for n, r in enumerate(DATA["rows"]):
            if not r["visible"]:
                continue
            body = {100: "Q Q Q", 1: "Q Q", 0: "Q filler filler filler", None: "unrelated"}[r["lexical"]]
            words = (Word(r["speaker"], 0, 1, body),)
            fixtures.append(
                Meeting(
                    id=r["recording_id"],
                    directory=tmp_path / str(n),
                    title="",
                    words=words,
                    started_at_ms=None,
                    duration_ms=1,
                    recorded_at_local=r["date"],
                )
            )
        for case in DATA["queries"]:
            metadata = DATA["meetings"][case.get("snapshot", "current")]
            meetings = [
                replace(
                    m,
                    metadata=metadata[m.id],
                    speakers=tuple(
                        LibrarySpeaker(s["id"], s["id"], None, 0, 0, background=s.get("background", False))
                        for s in metadata[m.id]["speakers"]
                    ),
                )
                for m in fixtures
            ]
            index.sync(LibrarySnapshot(meetings=tuple(meetings)))
            passages.sync(index.current)
            with index.db:
                for m, r in zip(meetings, (r for r in DATA["rows"] if r["visible"]), strict=True):
                    pair = {100: (127, 0), 4: (127, 1), 1: (1, 127), -1: (-127, 0)}.get(r["dense"])
                    code = bytes(x % 256 for x in pair) + bytes(254) if pair else None
                    index.db.execute(
                        "UPDATE passages SET ordinal=?,code=?,pending=0 WHERE key=?", (r["ordinal"], code, m.key)
                    )
            passages.future.result(timeout=10)
            hits = index.search_passages(case["query"], **case["filters"])
            assert [[h.recording_id, h.ordinal, str(h.score)] for h in hits] == case["expected"]
            assert index.search_passages(case["query"], **case["filters"], limit=1) == hits[:1]
    finally:
        index.close()


def test_index_replaces_and_evicts_source_generations(tmp_path):
    index = SearchIndex(tmp_path / "library", tmp_path / "cache")
    try:
        words = (Word("host", 20, 90, "one"), Word("reply", 10, 40, "two"), Word("host", 21, 50, "three"))
        m = Meeting(
            id="R", directory=tmp_path / "meeting", title="title", words=words, started_at_ms=None, duration_ms=100
        )
        index.sync(LibrarySnapshot(meetings=(m,)))
        (hit,) = index.search_passages("two", recording_id="R")
        assert (hit.source_speaker, hit.turn_ids, hit.positions, hit.start_ms) == ("reply", (1,), (1,), 10)
        index.sync(LibrarySnapshot(meetings=(replace(m, words=(Word("A", 0, 10, "new"),)),)))
        assert not index.search_passages("two")
        assert len(index.search_passages("new")) == 1
        index.sync(LibrarySnapshot(unavailable=True))
        assert not index.search_passages("new")
        assert not index.db.execute("SELECT id FROM passages").fetchall()
    finally:
        index.close()


def test_long_input_preserves_all_positions_in_bounded_work():
    word = Word("A", 0, 0, "spoken")
    words = [word] * 100_000
    tokenized_words = 0

    def count(value):
        nonlocal tokenized_words
        cost = value.count(" ") + 1
        tokenized_words += cost
        return cost + 10

    result = list(chunks(words, count))
    assert [len(p.positions) for p in result] == [120] * 833 + [40]
    assert [i for p in result for i in p.positions] == list(range(len(words)))
    assert tokenized_words <= 2 * len(words)


def test_late_inference_cannot_repopulate_removed_recording(tmp_path, monkeypatch):
    from threading import Event

    index = SearchIndex(tmp_path / "lib", tmp_path / "cache")
    started, release = Event(), Event()

    class PausedModel(Model):
        def encode(self, sequences):
            started.set()
            assert release.wait(10)
            return super().encode(sequences)

    model = PausedModel()
    monkeypatch.setattr(index.passages, "detect_model", lambda: None)
    monkeypatch.setattr("cassini_talk.inference_gate.suspended", lambda: False)
    index.passages.model = model
    m = Meeting(
        id="R",
        directory=tmp_path / "recording",
        title="",
        words=(Word("A", 0, 1, "spoken"),),
        started_at_ms=None,
        duration_ms=1,
    )
    try:
        index.sync_page(LibrarySnapshot(meetings=(m,)))
        (hit,) = index.search_passages("spoken")
        assert hit.positions == (0,) and started.wait(10)
        index.sync_page(LibrarySnapshot(unavailable=True))
        assert not index.search_passages("spoken")
        release.set()
        index.passages.future.result(timeout=10)
        assert not index.db.execute("SELECT id FROM passages").fetchall()
    finally:
        release.set()
        index.close()


def test_speech_blocks_embedding_admission(tmp_path, monkeypatch):
    from cassini_talk.inference_gate import embedding_slot, speech_priority, suspended

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    with speech_priority():
        assert suspended()
        with pytest.raises(BlockingIOError), embedding_slot():
            pytest.fail("Embedding slot acquired while speech had priority")


def test_page_bounds_dense_and_fused_passages(tmp_path, monkeypatch):
    from threading import Event

    pytest.importorskip("numpy")
    index = SearchIndex(tmp_path / "lib", tmp_path / "cache")
    passages = index.passages
    monkeypatch.setattr(passages, "detect_model", lambda: None)
    monkeypatch.setattr("cassini_talk.inference_gate.suspended", lambda: False)
    passages.model = Model()
    indexed = Event()
    passages.changed = indexed.set
    words = tuple(Word(str(i % 2), i, i + 1, "spoken") for i in range(150))
    meeting = Meeting(id="R", directory=tmp_path / "m", title="", words=words, started_at_ms=None, duration_ms=150)
    filters = dict(date="any", now_ms=0, tz="UTC", speaker=None, own=False, starred=None, dark=False)
    try:
        index.sync_page(LibrarySnapshot(meetings=(meeting,)))
        passages.sync(index.current)
        assert indexed.wait(10)
        for query, count in (("unrelated", 32), ("spoken", 100)):
            index.page_results(query, **filters)
            passages._query_future.result(timeout=10)
            hits, _ = index.page_results(query, **filters)
            assert len(hits) == count
    finally:
        index.close()


def test_busy_backfill_returns_lexical_then_refreshes_dense(tmp_path, monkeypatch):
    from threading import Event

    pytest.importorskip("numpy")
    index = SearchIndex(tmp_path / "lib", tmp_path / "cache")
    started, release, refreshed = Event(), Event(), Event()

    class PausedModel(Model):
        def encode(self, sequences):
            if not release.is_set():
                started.set()
                assert release.wait(10)
            return super().encode(sequences)

    passages = index.passages
    monkeypatch.setattr(passages, "detect_model", lambda: None)
    monkeypatch.setattr("cassini_talk.inference_gate.suspended", lambda: False)
    passages.model = PausedModel()
    meeting = Meeting(
        id="R",
        directory=tmp_path / "m",
        title="",
        started_at_ms=None,
        duration_ms=2,
        words=(Word("A", 0, 1, "spoken"), Word("B", 1, 2, "other")),
    )
    try:
        index.sync_page(LibrarySnapshot(meetings=(meeting,)))
        passages.sync(index.current)
        assert started.wait(10)
        with index.db:
            index.db.execute("UPDATE passages SET code=?,pending=0 WHERE ordinal=1", (Model().encode([[]])[0],))
        assert [h.text for h in index.search_passages("spoken")] == ["spoken"]
        passages.changed = refreshed.set
        assert [h.text for h in index.search_passages("spoken")] == ["spoken"]
        release.set()
        passages._query_future.result(timeout=10)
        assert refreshed.wait(10)
        assert [h.text for h in index.search_passages("spoken")] == ["spoken", "other"]
    finally:
        release.set()
        index.close()


def test_closing_index_kills_active_embedding_child(tmp_path, monkeypatch):
    import subprocess
    import sys
    from threading import Event
    from types import SimpleNamespace

    from cassini_talk.embedding_model import EmbeddingModel

    index = SearchIndex(tmp_path / "lib", tmp_path / "cache")
    monkeypatch.setitem(sys.modules, "sentencepiece", SimpleNamespace(SentencePieceProcessor=lambda **kwargs: None))
    model = EmbeddingModel(tmp_path, index.passages.stopped)
    index.passages.model = model
    spawned = Event()
    popen = subprocess.Popen
    children = []

    def launch(_args, **kwargs):
        child = popen([sys.executable, "-c", "from threading import Event; Event().wait()"], **kwargs)
        children.append(child)
        spawned.set()
        return child

    monkeypatch.setattr(subprocess, "Popen", launch)
    future = index.passages.worker.submit(model.encode, [[2, 1]])
    try:
        assert spawned.wait(10)
        index.close()
        assert future.result(timeout=10) is None
        assert children[0].returncode < 0
    finally:
        for child in children:
            child.kill()
            child.wait()
