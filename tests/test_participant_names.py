# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1220: Talk participant names from the browser extension name the transcript's speakers."""

import base64
import json

import pytest

from cassini_talk.capture_sources import BrowserStreams
from cassini_talk.library import LibraryScanner, _participant_name
from cassini_talk.meeting_store import read_metadata, update_metadata
from cassini_talk.recording_session import BrowserHost
from cassini_talk.transcription import may_recognise, prepare_tracks, track_speaker, update_progress_metadata

PCM = base64.b64encode(b"\x01\x00" * 4800).decode()


def _record(tmp_path, sources, *, use_selection):
    """Record browser spans: (span id, source id, label, labelSource) in order."""
    host = BrowserHost(tmp_path, clock=lambda: 0.0)
    host.handle(dict(type="start"))
    if use_selection:
        host.audio_sink = BrowserStreams(host.session)
    for index, (span, source, label, label_source) in enumerate(sources):
        host.handle(
            dict(
                type="track",
                id=span,
                label=label,
                kind="remote",
                sampleRate=48000,
                channels=1,
                sourceTrackId=source,
                **({"labelSource": label_source} if label_source else {}),
            )
        )
        host.handle(dict(type="audio", id=span, sequence=0, offsetMs=index * 1000, pcm=PCM))
    host.handle(dict(type="stop"))
    return host.session


@pytest.mark.parametrize("use_selection", [False, True])
def test_dom_participant_names_become_speaker_names(tmp_path, use_selection):
    session = _record(
        tmp_path,
        [
            ("span-a", "receiver-a", "Ada Lovelace", "dom"),
            ("span-b", "receiver-b", "remote: janus-audio", None),
            ("span-c", "receiver-c", "remote: janus-audio", "browser"),
            ("span-d", "receiver-d", "Grace​  Hopper", "dom"),
        ],
        use_selection=use_selection,
    )
    saved = json.loads((session.directory / "session.json").read_text())
    assert [t.get("labelSource") for t in saved["tracks"]] == ["dom", "browser", "browser", "dom"]
    (meeting,) = LibraryScanner(tmp_path).scan().meetings
    assert [t.participant_name for t in meeting.tracks] == ["Ada Lovelace", None, None, "Grace Hopper"]
    tracks, speakers = prepare_tracks(meeting)
    named = {speakers[t["speaker"]]["name"]: speakers[t["speaker"]]["provenance"] for t in tracks}
    assert named == {"Ada Lovelace": "source", None: "unnamed", "Grace Hopper": "source"}
    # Browser track labels are track ids, never names.
    assert all("janus" not in str(s["name"]) for s in speakers.values())


def test_a_later_span_of_one_source_can_carry_its_name(tmp_path):
    session = _record(
        tmp_path,
        [("span-1", "receiver-a", "remote: x", None), ("span-2", "receiver-a", "Ada", "dom")],
        use_selection=False,
    )
    (meeting,) = LibraryScanner(session.directory.parent).scan().meetings
    tracks, speakers = prepare_tracks(meeting)
    assert {t["speaker"] for t in tracks} == {"track-receiver-a"}
    assert speakers["track-receiver-a"]["name"] == "Ada"
    assert speakers["track-receiver-a"]["provenance"] == "source"


def test_participant_name_is_cleaned_and_only_from_dom_labels():
    assert _participant_name(dict(label=" Ada\n\tLovelace\x07 ", labelSource="dom"), "remote") == "Ada Lovelace"
    assert _participant_name(dict(label="‮Ada", labelSource="dom"), "remote") == "Ada"
    assert _participant_name(dict(label="é" * 500, labelSource="dom"), "remote") == "é" * 200
    assert _participant_name(dict(label="Ada", labelSource="browser"), "remote") is None
    assert _participant_name(dict(label="Ada"), "remote") is None
    assert _participant_name(dict(label=" ​ ", labelSource="dom"), "remote") is None
    assert _participant_name(dict(label=["Ada"], labelSource="dom"), "remote") is None
    for kind in ("microphone", "local", "system"):
        assert _participant_name(dict(label="Ada", labelSource="dom"), kind) is None


def test_track_speaker_uses_a_participant_name_only_for_other_people():
    assert track_speaker(dict(id="r", kind="remote", name="Ada")) == ("track-r", "Ada", "source")
    assert track_speaker(dict(id="r", kind="remote", name=None)) == ("track-r", None, "unnamed")
    assert track_speaker(dict(id="m", kind="microphone", name="Ada"))[1:] == ("Me", "source")
    assert track_speaker(dict(id="s", kind="system", name="Ada"))[1:] == ("The others", "source")


def test_transcribe_again_fills_unnamed_speakers_but_keeps_choices(tmp_path):
    session = _record(tmp_path, [("span-a", "receiver-a", "Ada", "dom")], use_selection=False)
    directory = session.directory
    previous = [
        dict(id="track-a", name=None, provenance="unnamed", colourIndex=0),
        dict(id="track-b", name=None, provenance="unnamed", colourIndex=1, nameCleared=True),
        dict(id="track-c", name="Edited", provenance="user", colourIndex=2),
        dict(id="track-d", name="Voice", provenance="recognised", colourIndex=3),
        dict(id="track-e", name="Old", provenance="source", colourIndex=4),
    ]
    update_metadata(directory, speakers=previous)
    planned = {
        s["id"]: dict(id=s["id"], name="Call " + s["id"][-1], provenance="source", colourIndex=s["colourIndex"])
        for s in previous
    }
    update_progress_metadata(directory, planned, etaMinutes=None)
    names = {s["id"]: (s["name"], s["provenance"]) for s in read_metadata(directory)["speakers"]}
    assert names == {
        "track-a": ("Call a", "source"),
        "track-b": (None, "unnamed"),
        "track-c": ("Edited", "user"),
        "track-d": ("Voice", "recognised"),
        "track-e": ("Call e", "source"),
    }


def test_a_saved_voice_match_never_renames_a_call_name():
    assert not may_recognise("track-a", dict(name="Ada", provenance="source"))
    assert not may_recognise("track-a", dict(name="Ada", provenance="user"))
    assert not may_recognise("track-a", dict(name=None, provenance="unnamed", nameCleared=True))
    assert may_recognise("track-a", dict(name=None, provenance="unnamed"))
    assert may_recognise("track-a", {})
    # Me and The others keep their existing behaviour.
    assert may_recognise("others", dict(name="The others", provenance="source"))


def test_a_saved_voice_only_suggests_for_a_call_named_participant(tmp_path):
    """A queue match never renames Bob nor links his audio to the saved voice Alice."""
    from durable import Finished
    from test_voice_queue import Models
    from test_voice_store import embedding

    from cassini_talk.recording_session import RecordingSession
    from cassini_talk.transcription import TranscriptionQueue
    from cassini_talk.voice_store import VoiceStore, sample_window

    session = RecordingSession(tmp_path, source="browser")
    session.add_track("span-b", "Bob", "remote", 16000, 1, label_source="dom", source_track_id="receiver-b")
    session.append("span-b", b"\1\0" * 80000, 0)
    session.append("span-b", b"\1\0" * 80000, 5000)
    session.finish()
    directory = session.directory
    store = VoiceStore(tmp_path / "private")
    store.refresh()
    key = "Received-12345678-1234-4234-8234-123456789abc"
    store.commit_job(key, {"guest": dict(embedding=embedding(), seconds=8)}, 0)
    store.remember(key, "guest", "Alice")
    finished = Finished()

    class Client:
        def __init__(self, *_args, **_kwargs):
            pass

        def start(self):
            return self

        def cancel(self):
            pass

        def close(self):
            pass

        def process_tracks(self, tracks, notify):
            notify(
                dict(
                    type="progress",
                    trackId=tracks[0]["id"],
                    trackOrder=0,
                    language="en",
                    etaMinutes=1,
                    words=[dict(text="Hello", startMs=0, endMs=9000)],
                )
            )
            return dict(diagnostics=[])

        def voiceprints(self, tracks, options, heartbeat):
            (track,) = tracks
            return {track["speaker"]: dict(embedding=embedding(), seconds=8, windows=[dict(startMs=200, endMs=8200)])}

    queue = TranscriptionQueue(
        lambda _: None,
        finished,
        bundle=tmp_path,
        root=tmp_path,
        client_factory=Client,
        diarization_models=Models(),
        voice_models=Models(),
        voice_store=store,
    )
    try:
        assert queue.enqueue(directory)
        finished.wait(1)
    finally:
        queue.close()
    metadata = read_metadata(directory)
    assert metadata["transcript"]["status"] == "done"
    (speaker,) = metadata["speakers"]
    assert (speaker["id"], speaker["name"], speaker["provenance"]) == ("track-receiver-b", "Bob", "source")
    assert store.meeting(directory)["speakers"]["track-receiver-b"]["match"]["state"] == "suggested"
    assert not store.has_match(directory, "track-receiver-b")
    (alice,) = store.snapshot()["voices"]
    assert directory.name not in alice["meetings"]
    assert sample_window(store.meeting(directory), alice["id"]) is None
