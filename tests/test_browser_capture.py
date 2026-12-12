# SPDX-License-Identifier: GPL-3.0-or-later
"""Every browser recording is a service capture: its writer, per session, without devices."""

import base64
import json
import wave
from pathlib import Path

from browser_fixture import Tap, asked_audio, local, remote, wait_for

from cassini_talk.browser_service import request


def recording_ids(service):
    return sorted(s["captureId"] for s in request(path=service.path)["statuses"] if s.get("recording"))


def test_independent_writers_copy_only_the_selected_microphone(service):
    root = service.registry.parent
    one = asked_audio(service, service.path, "first", title="first")
    two = asked_audio(service, service.path, "second", microphone=False, title="second", key=("synthetic", 2))
    try:
        assert one.started["path"] != two.started["path"]
        assert Tap.instances == [], "a sender-me-v1 companion records Me from the page"
        local(one, "local-one")
        local(two, "local-two")
        remote(one, "remote-one")
        remote(two, "remote-two")
        assert recording_ids(service) == ["first", "second"]
        one.handle(dict(type="stop"))
        assert recording_ids(service) == ["second"]
        two.handle(
            dict(
                type="audio",
                id="remote-two",
                sequence=1,
                offsetMs=200 + 4 * 1000 / 48000,
                pcm=base64.b64encode(b"\x02\x00" * 4).decode(),
            )
        )
        two.handle(dict(type="stop"))
        manifests = [json.loads((p / "session.json").read_text()) for p in sorted(root.iterdir())]
        assert len(manifests) == 2 and all(m["state"] == "completed" for m in manifests)
        first = next(m for m in manifests if m["title"] == "first")
        second = next(m for m in manifests if m["title"] == "second")
        assert [t["kind"] for t in first["tracks"]] == ["local", "remote"]
        assert [t["kind"] for t in second["tracks"]] == ["remote"]
        assert first["tracks"][0]["labelSource"] == "browser"
        assert first["tracks"][0]["startOffsetMs"] == 200 and first["tracks"][0]["frames"] == 4
        assert second["tracks"][0]["frames"] == 8
        for folder in root.iterdir():
            metadata = json.loads((folder / "session.json").read_text())
            for track in metadata["tracks"]:
                with wave.open(str(folder / track["file"])) as audio:
                    assert audio.getnframes() == track["frames"]
        wait_for(lambda: len(service.recordings) == 2, message="both saved")
    finally:
        one.close()
        two.close()


def test_an_older_companion_gets_the_apps_microphone(service):
    audio = asked_audio(service, service.path, "older", capture_local=None)
    try:
        assert audio.started["type"] == "started"
        assert [t.kind for t in Tap.instances] == ["microphone"]
    finally:
        audio.close()


def test_losing_the_audio_link_keeps_only_that_recording_on_the_computers_sound(service):
    one = asked_audio(service, service.path, "first")
    two = asked_audio(service, service.path, "second", microphone=False, key=("synthetic", 2))
    try:
        local(one, "local-one")
        remote(one, "remote-one")
        remote(two, "remote-two")
        one.close()
        first = service.registry.get("first")
        wait_for(lambda: first.browser_lost and "system" in first.native_taps, message="computer sound")
        assert recording_ids(service) == ["first", "second"]
        value = json.loads((Path(one.started["path"]) / "session.json").read_text())
        assert value["state"] == "recording"
        lost = [e for e in value["events"] if e["type"] == "othersSource"][-1]
        assert lost["source"] == "system" and lost["reason"] == "lost"
        assert first.microphone is None, "Me stays the page's: no native microphone opens"
        assert not service.registry.get("second").browser_lost
        two.handle(dict(type="stop"))
    finally:
        one.close()
        two.close()


def test_a_duplicate_identity_is_refused_without_an_orphan_folder(service):
    one = asked_audio(service, service.path, "same", microphone=False)
    two = asked_audio(service, service.path, "same", microphone=False, key=("synthetic", 2))
    try:
        assert two.started["type"] == "error" and "identity already exists" in two.started["message"]
        assert len(list(service.registry.parent.iterdir())) == 1
        one.handle(dict(type="stop"))
    finally:
        one.close()
        two.close()


def test_a_protocol_error_ends_that_recording_with_its_problem(service):
    audio = asked_audio(service, service.path, "broken", microphone=False)
    try:
        path = Path(audio.started["path"])
        reply = audio.handle(dict(type="audio", id="never-declared", sequence=0, offsetMs=0, pcm=""))
        assert reply["type"] == "error"
        wait_for(lambda: service.registry.get("broken").finished, message="finished")
        manifest = json.loads((path / "session.json").read_text())
        assert manifest["state"] == "interrupted" and manifest["problem"]
    finally:
        audio.close()


def test_the_apps_stop_and_the_companions_stop_join_one_save(service):
    audio = asked_audio(service, service.path, "joined", microphone=False)
    try:
        remote(audio, "remote")
        path = audio.started["path"]
        stopped = request("stop-all", path=service.path)
        assert stopped["stoppedPaths"] == [path]
        audio.handle(dict(type="stop"))
        manifest = json.loads((Path(path) / "session.json").read_text())
        assert manifest["state"] == "completed"
        assert [e["reason"] for e in manifest["events"] if e["type"] == "end"] == ["user"]
    finally:
        audio.close()


def test_the_apps_source_selection_reaches_the_live_writer(service):
    audio = asked_audio(service, service.path, "selected", capture_local=False)
    try:
        remote(audio, "remote")
        path = audio.started["path"]
        result = request("selection", path=service.path, directory=path, me=False, others=True)
        assert result.get("error") is None, result
        manifest = json.loads((Path(path) / "session.json").read_text())
        assert manifest["events"][-1]["type"] == "selection" and manifest["events"][-1]["me"] is False
        audio.handle(dict(type="stop"))
    finally:
        audio.close()
