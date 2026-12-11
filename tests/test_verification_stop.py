# SPDX-License-Identifier: GPL-3.0-or-later
"""Five synthetic senders through both private native hosts and the desktop broker."""

import json
import socket
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_browser_capture import server  # noqa: F401
from test_browser_service import meeting, wait_for
from test_capture_record import declare, pcm
from verified_fixture import signal

from cassini_talk import browser_control_host, browser_host, browser_service
from cassini_talk.call_admission import CAPABILITIES
from cassini_talk.recording_session import read_message, write_message


@contextmanager
def native_port(host, **kwargs):
    with ThreadPoolExecutor(1) as worker:
        client, host_socket = socket.socketpair()
        with client, host_socket, client.makefile("rwb") as browser, host_socket.makefile("rwb") as stream:
            client.settimeout(10)
            done = worker.submit(host, input_stream=stream, output_stream=stream, **kwargs)
            try:
                yield browser
            finally:
                client.shutdown(socket.SHUT_WR)
                assert done.result(10) == 0


@pytest.mark.parametrize("renew", [True, False], ids=["renew-then-hang-up", "expire-with-audio"])
def test_five_saved_tracks_and_stop_notice(server, monkeypatch, renew):  # noqa: F811
    service, path, library = server
    clock = [0.0]
    monkeypatch.setattr(service, "clock", lambda: clock[0])
    monkeypatch.setattr(browser_service, "service_path", lambda: path)
    row = meeting(3)
    with (
        native_port(browser_control_host.main, path=path) as control,
        native_port(browser_host.main, broker_closed=lambda: None) as audio,
    ):

        def audio_request(packet):
            write_message(audio, packet)
            return read_message(audio)

        def evidence(sequence, state=None, reason=None):
            tabs = []
            if state is not None:
                tab = signal(row)
                tab["callEvidence"].update(state=state, reason=reason)
                tabs.append(tab)
            write_message(control, dict(type="callSignals", sequence=sequence, browserInstance="profile", tabs=tabs))
            wait_for(lambda: any(b.signals_sequence == sequence for b in service.browsers.values()))

        caps = CAPABILITIES | {"independent-sessions-v1", "sender-me-v1", "multi-stream-v1"}
        write_message(control, dict(type="hello", version=1, capabilities=sorted(caps)))
        assert read_message(control)["type"] == "configure"
        write_message(control, dict(type="configured", capabilities=sorted(CAPABILITIES)))
        write_message(control, dict(type="status", recording=False, sessions=[]))
        write_message(control, dict(type="meetings", meetings=[row]))
        service.auto_record = True
        evidence(0, "active", "activeCall")
        command = read_message(control)
        assert command["action"] == "start" and command["captureLocal"]
        capture_id = "five-voices"
        started = audio_request(
            dict(
                command,
                type="start",
                version=1,
                captureId=capture_id,
                documentGeneration=row["documentGeneration"],
                callGeneration=row["callGeneration"],
                timelineOriginMs=int(time.time() * 1000),
            )
        )
        assert started["type"] == "started", started
        directory = Path(started["path"])
        status = dict(tabId=3, recording=True, captureId=capture_id, path=str(directory))
        write_message(
            control,
            dict(type="result", requestId=command["requestId"], ok=True, status=dict(status, sessions=[status])),
        )
        tracks = {f"input-{i}": "local" if i == 0 else "remote" for i in range(5)}
        for track, kind in tracks.items():
            assert audio_request(dict(declare(track, track), sampleRate=8000, kind=kind))["type"] == "ack"

        # Contiguous four-second blocks with a distinct sample for each
        # source and block reveal missing, substituted or duplicated PCM.
        blocks = 32 if renew else 31
        for block in range(blocks):
            clock[0] = block * 4
            for i, track in enumerate(tracks):
                sample = bytes((i + 1, block))
                assert (
                    audio_request(pcm(track, 32000, sequence=block, offset=block * 4000, value=sample))["type"] == "ack"
                )
            if block == 0:
                clock[0] = 4
                # The page disappears from the control snapshot while PCM continues.
                evidence(1)
            elif block == 30:
                clock[0] = 123.999
                if renew:
                    evidence(2, "active", "activeCall")
                service.policy()
                assert not service.captures[capture_id].stop_requested.is_set()

        clock[0] = blocks * 4
        service.policy()
        if renew:
            assert not service.captures[capture_id].stop_requested.is_set()
            evidence(3, "inactive", "callEnded")
        wait_for(lambda: service.snapshot()["recordings"])
        # A queued extension update can briefly report the finished session as
        # active again before its final stopped status arrives.
        write_message(control, dict(type="status", **status))
        write_message(control, dict(type="status", **dict(status, recording=False, message="extension stopped")))
        wait_for(lambda: any(b.status.get("message") == "extension stopped" for b in service.browsers.values()))
        service.policy()
        snapshot = service.snapshot()
        assert len(snapshot["recordings"]) == 1
        recording = snapshot["recordings"][0]
        assert recording["path"] == str(directory)
        assert recording["stopCause"] == ("callEnded" if renew else "verificationLost")
        history = snapshot["verificationHistory"]
        assert [e["event"] for e in history] == (["loss", "return", "stop"] if renew else ["loss", "expiry"])
        assert len({e["call"] for e in history}) == len({e["document"] for e in history}) == 1
        observed = [e["observedAt"] for e in history]
        assert observed == sorted(observed)
        assert all(e["observedAt"] >= e["at"] for e in history)
        assert history[0]["reason"] == "pageUnavailable"
        assert list(library.rglob("session.json")) == [directory / "session.json"]
        manifest = json.loads((directory / "session.json").read_text())
        assert manifest["state"] == "completed"
        assert [e["reason"] for e in manifest["events"] if e["type"] == "end"] == ["callEnded" if renew else "pageGone"]
        assert len(manifest["tracks"]) == 5
        for i, (identifier, kind) in enumerate(tracks.items()):
            track = next(t for t in manifest["tracks"] if t["sourceTrackId"] == identifier)
            assert track["kind"] == kind and track["ended"]
            assert track["startOffsetMs"] == 0 and track["frames"] == blocks * 32000
            with wave.open(str(directory / track["file"])) as wav:
                for block in range(blocks):
                    assert wav.readframes(32000) == bytes((i + 1, block)) * 32000
                assert not wav.readframes(1)
