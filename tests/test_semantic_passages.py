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
            hits = index.search_passages(case["query"], **case["filters"])
            assert [[h.recording_id, h.ordinal, str(h.score)] for h in hits] == case["expected"]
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
