# SPDX-License-Identifier: GPL-3.0-or-later
"""D124 desktop selection and interoperability with the shared edit vectors."""

from pathlib import Path

import pytest

from zirmeto import library_location as location
from zirmeto import portable
from zirmeto.library_v2 import edit
from zirmeto.portable_writer import MANIFEST_MIME, chunk_set

VECTORS = Path(__file__).parents[1] / "ux/library-vectors/round-trip"


def test_library_precedence_and_existing_install(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("ZIRMETO_LIBRARY_DIR", raising=False)
    old, new = tmp_path / "Music/Cassini", tmp_path / "Music/Zirmeto"
    assert location.primary() == new and not new.exists()
    new.mkdir(parents=True)
    assert location.primary() == new
    old.mkdir()
    assert location.primary() == old
    assert list(location.existing_defaults()) == [old, new]
    new.rmdir()
    assert location.primary() == old
    legacy = tmp_path / "config/cassini/library.json"
    legacy.parent.mkdir(parents=True)
    legacy.touch()
    location.save(dict(version=1, primary=str(tmp_path / "Offline"), aliases={}, pending=[]))
    assert location.display_folder() == "Offline"


@pytest.mark.parametrize("generation", ["legacy", "zirmeto", "edited"])
def test_identity_rewrite(tmp_path, generation):
    original = VECTORS / f"identity-{generation}.opus"
    live = portable.read_meeting(original)
    assert live.title == ("Revised schedule" if generation == "edited" else "Project sync")
    assert live.manifest["meeting"]["startedAt"] == "2026-11-23T14:36:00+01:00"
    assert live.manifest["x"]["codemyriad.io"]["meeting"]["speakers"][0]["provenance"] == "user"
    assert live.speakers[0].label == "Sam"
    words = portable.load_words(live, live.default_transcript_id)
    assert (
        " ".join(w.text for w in words)
        == ("Buongiorno" if generation == "edited" else "Ciao") + ", José! Bonjour, ça va ?"
    )
    digest = portable.verify_audio(original, live)
    assert digest.state == portable.State.OK and live.manifest["meeting"]["id"] == "mtg_" + digest.sha256
    with original.open("rb") as stream:
        vendor, fields = edit.comment_fields(stream)
    fields += [b"cAsSiNi_unknown=stale", b"ZiRmEtO_future=stale"]
    live.manifest["meeting"]["title"] = "Revised schedule"
    tags, _ = chunk_set(edit.MANIFEST_PREFIX, live.manifest, MANIFEST_MIME)
    result = edit.rewrite_fields(fields, live, dict(tags, TITLE="Revised schedule"))
    stage = tmp_path / "edit.opus"
    edit.rewrite(original, stage, result, vendor)
    assert edit.verify(stage) == digest.sha256
    assert not any(field.upper().startswith((b"ZIRMETO_", b"CASSINI_UNKNOWN")) for field in result)
    edited = portable.read_meeting(stage)
    assert edited.title == "Revised schedule"
    assert portable.load_words(edited, edited.default_transcript_id) == words


def test_prefer_complete_generation_and_never_borrow_chunks():
    def read(name):
        with (VECTORS / f"identity-{name}.opus").open("rb") as stream:
            return portable.read_header(stream)

    head, old, _ = read("edited")
    _, new, _ = read("zirmeto")
    for comments in (old + new, new + old):
        assert portable.interpret(head, comments).title == "Project sync"
    partial = [(k, v) for k, v in new if not (k.startswith("ZIRMETO_TX_") and k.endswith("_000"))]
    assert portable.interpret(head, partial + old).title == "Revised schedule"
    assert not portable.interpret(head, partial + [(k, v) for k, v in old if k != "CASSINI_PAYLOAD_000"]).is_readable
