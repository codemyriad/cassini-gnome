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
    result = edit.rewrite_fields(fields, live, {"TITLE": "Revised schedule"})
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


def test_localized_upgrade(tmp_path, monkeypatch):
    import subprocess
    import sys

    pytest.importorskip("gi.repository.GLib")

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ZIRMETO_LIBRARY_DIR", raising=False)
    old = tmp_path / "Musica/Cassini"
    old.mkdir(parents=True)
    new = tmp_path / "Music/Zirmeto"
    new.mkdir(parents=True)
    (tmp_path / "user-dirs.dirs").write_text(f'XDG_MUSIC_DIR="{old.parent}"\n')
    # GLib caches the XDG directories process-wide. Use a fresh profile.
    probe = """
from zirmeto import library_location as location
print(location.primary())
for path in location.existing_defaults():
    print(path)
"""
    paths = subprocess.check_output([sys.executable, "-c", probe], cwd=Path(location.__file__).parents[1], text=True)
    assert list(map(Path, paths.splitlines())) == [old, old, new]


def test_dangling_library(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ZIRMETO_LIBRARY_DIR", raising=False)
    new = tmp_path / "Music/Zirmeto"
    new.mkdir(parents=True)
    link = new.parent / "Cassini"
    link.symlink_to(tmp_path / "offline")
    from zirmeto.library_publication import capture_parent
    from zirmeto.received import import_one

    assert location.primary() == link
    with pytest.raises(FileNotFoundError):
        capture_parent(location.primary())
    with pytest.raises(FileNotFoundError):
        import_one(next(OPUS.glob("002-*.opus")))
    assert not link.exists() and not list(new.iterdir())
    assert location.folder_text("companion.privacy.folder")


def retag(path, generation="ZIRMETO_", *, extra=False, disagree=False):
    live = portable.read_meeting(path)
    tags = live.tags.copy()
    if live.manifest:
        if disagree:
            tags[live.transcripts[0].payload_ref["prefix"] + "RAW_BYTES"] = "0"
        if extra:
            live.manifest["transcripts"][1]["format"] = "future.format"
        for group in ("transcripts", "readableTranscripts"):
            for entry in live.manifest.get(group, []):
                ref = entry["payloadRef"]
                ref["prefix"] = ref["prefix"].replace(portable.WRITE_PREFIX, generation)
        tags.update(chunk_set(edit.MANIFEST_PREFIX, live.manifest, MANIFEST_MIME)[0])
    comments = [(k.replace(portable.WRITE_PREFIX, generation), v) for k, v in tags.items()]
    with path.open("rb") as stream:
        head, _, _ = portable.read_header(stream)
        return portable.interpret(head, comments, stream=stream)


OPUS = Path(__file__).parent / "conformance/opus"


@pytest.mark.parametrize("number", ["009", "010", "011", "015"])
def test_new_family_diagnostics(number):
    path = next(OPUS.glob(number + "-*.opus"))
    old = portable.read_meeting(path)
    live = retag(path)
    assert (live.state, live.reason) == (old.state, old.reason)
    assert portable.verify_audio(path, live).state == portable.verify_audio(path, old).state
    if number == "011":
        assert live.warnings[0].code == "tag-manifest-disagreement"


@pytest.mark.parametrize("generation", portable.READ_PREFIXES)
def test_preserve_display_and_unsupported_variant(generation):
    path = next(OPUS.glob("026-*.opus"))
    live = retag(path, generation, extra=True)
    assert live.is_readable
    fields = edit.rewrite_fields([], live, {})
    tags = dict(field.decode().split("=", 1) for field in fields)
    edited = portable.interpret(b"", list(tags.items()))
    (display,) = edited.manifest["readableTranscripts"]
    assert display["id"] == "display"
    assert edited.transcripts[1].format == "future.format"
    for ref in (display["payloadRef"], edited.transcripts[1].payload_ref):
        prefix = ref["prefix"]
        assert prefix.startswith(portable.WRITE_PREFIX)
        copied = {k: v for k, v in live.tags.items() if k.startswith(prefix)}
        assert len(copied) == 7 and copied.items() <= tags.items()


def test_new_family_transcript_warning():
    live = retag(next(OPUS.glob("026-*.opus")), disagree=True)
    assert any(w.code == "tag-manifest-disagreement" and w.tag.endswith("_RAW_BYTES") for w in live.warnings)
