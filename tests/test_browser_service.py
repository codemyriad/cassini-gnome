# SPDX-License-Identifier: GPL-3.0-or-later
"""The browser service end to end on a private socket: calls-v2 events from a
synthetic companion, the recordings they start and stop, and the app's pushed
state (D-1443)."""

import base64
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from browser_fixture import BOUND, Audio, Companion, Tap, history, start_packet, status, wait_for

from cassini_talk.broker_lifecycle import PROTOCOL
from cassini_talk.browser_service import connect, read_packet, request, send_packet


def automatic(service, enabled=True):
    request("configure", path=service.path, autoRecord=enabled)


def recording(service, tab=None):
    """The live recording's status row (of `tab`, if given)."""
    for row in status(service)["statuses"]:
        if row.get("recording") and (tab is None or row["tabId"] == tab):
            return row
    return None


def saved(service, path):
    return wait_for(
        lambda: next((r for r in status(service)["recordings"] if r["path"] == path), None),
        message=f"saved entry for {path}",
    )


def events(service):
    return [(e["event"], e.get("reason")) for e in history(service)]


def test_calls_v2_handshake_and_meetings_reach_the_status(service):
    companion = Companion(service.path)
    try:
        companion.meeting(4, title="Standup", call="call-1")
        snapshot = wait_for(lambda: (s := status(service))["meetings"] and s)
        (peer,) = snapshot["browserPeers"]
        assert peer["callsV2"] and peer["automaticVerified"]
        (meeting,) = snapshot["meetings"]
        assert meeting["title"] == "Standup" and meeting["hook"] == "ready"
        assert meeting["callGeneration"] == "call-1" and "callId" not in meeting
        assert ("hooked", None) in events(service)
    finally:
        companion.close()


def test_an_older_companion_records_manually_but_never_automatically(service):
    automatic(service)
    companion = Companion(service.path, capabilities=("independent-sessions-v1",))
    try:
        companion.meeting(4)
        companion.send(dict(type="callStarted", tabId=4, callId="call-1"))
        wait_for(lambda: status(service)["browserPeers"])
        assert not status(service)["browserPeers"][0]["automaticVerified"]
        assert not [c for c in companion.commands if c.get("action") == "start"]
        meeting = status(service)["meetings"][0]["id"]
        assert "error" not in request("start", path=service.path, id=meeting)
        (command,) = companion.commands
        assert command["captureLocal"] is False and command["microphone"] is True
    finally:
        companion.close()


def test_call_started_starts_an_automatic_recording_and_call_ended_stops_it(service):
    automatic(service)
    companion = Companion(service.path)
    try:
        companion.call_started(4, "call-1")
        audio = companion.started(4)
        (command,) = companion.commands
        assert {k: command[k] for k in command if k != "requestId"} == dict(
            type="command",
            action="start",
            tabId=4,
            mode="tracks",
            independent=True,
            captureLocal=True,
            microphone=True,
            keepOnNavigation=True,
            callGeneration="call-1",
        )
        row = wait_for(lambda: recording(service, 4))
        assert row["automatic"] and row["route"] == "browser"
        # Someone speaks: this is a real call, so it is kept when it ends.
        audio.remote(loud=True, ms=1200)
        wait_for(lambda: service.policy.recordings[("browser-1", 4)].remote_speech, message="remote speech")
        companion.call_ended(4, "call-1", "peersClosed")
        stop = wait_for(lambda: next((c for c in companion.commands if c["action"] == "stop"), None))
        assert stop["captureId"] == audio.capture_id and stop["reason"] == "callEnded"
        entry = saved(service, row["path"])
        assert entry.get("stopCause") == "callEnded" and not entry.get("discard")
        manifest = json.loads((Path(row["path"]) / "session.json").read_text())
        assert [e["reason"] for e in manifest["events"] if e["type"] == "end"] == ["callEnded"]
        assert [e for e in events(service) if e[0] in ("callStarted", "recordingStarted", "callEnded")] == [
            ("callStarted", None),
            ("recordingStarted", None),
            ("callEnded", "peersClosed"),
        ]
    finally:
        companion.close()


def test_a_call_that_ends_within_a_minute_without_remote_speech_is_discarded(service):
    automatic(service)
    companion = Companion(service.path)
    try:
        companion.call_started(4, "call-1")
        audio = companion.started(4)
        row = wait_for(lambda: recording(service, 4))
        audio.remote(loud=False, ms=200)
        companion.call_ended(4, "call-1", "peersClosed")
        entry = wait_for(lambda: saved(service, row["path"]).get("discard") and saved(service, row["path"]))
        assert "stopCause" not in entry
        assert ("discarded", None) in events(service)
    finally:
        companion.close()


def test_speech_heard_before_a_call_ends_keeps_it_even_if_its_report_is_late(service, monkeypatch):
    """The capture hears a second of remote speech, but its report to the
    policy (a worker) is held until after the callEnded: the recording is
    judged on what it heard, so it is kept, not discarded as a false start."""
    held, release = threading.Event(), threading.Event()
    original = service._on_capture_event

    def gated(capture, event):
        if event == "speech-remote":
            held.set()
            assert release.wait(BOUND), "the test never released the speech report"
        original(capture, event)

    monkeypatch.setattr(service, "_on_capture_event", gated)
    automatic(service)
    companion = Companion(service.path)
    key = ("browser-1", 4)
    try:
        companion.call_started(4, "call-1")
        audio = companion.started(4)
        row = wait_for(lambda: recording(service, 4))
        audio.remote(loud=True, ms=1200)  # answered: the capture has heard it
        assert held.wait(BOUND)
        capture = service.registry.get(audio.capture_id)
        assert capture.speech["remote"].heard
        assert not service.policy.recordings[key].remote_speech, "the report was not held"
        companion.call_ended(4, "call-1", "peersClosed")
        entry = wait_for(lambda: saved(service, row["path"]).get("stopCause") and saved(service, row["path"]))
        wait_for(lambda: not service._queues, message="the stop's job done")
        assert entry["stopCause"] == "callEnded" and not capture.discard_requested
        assert ("discarded", None) not in events(service)
        # The late report finds the next recording of the tab, if any, not this one.
        release.set()
        wait_for(lambda: not service.busy(), message="the late report handled")
        assert not saved(service, row["path"]).get("discard")
    finally:
        release.set()
        companion.close()


def test_the_users_stop_suppresses_that_call_but_not_the_next(service):
    automatic(service)
    companion = Companion(service.path)
    try:
        companion.call_started(4, "call-1")
        companion.started(4)
        row = wait_for(lambda: recording(service, 4))
        result = request("stop", path=service.path, id=row["id"])
        assert result["stoppedPath"] == row["path"]
        saved(service, row["path"])
        companion.call_started(4, "call-1")
        wait_for(lambda: ("suppressed", None) in events(service), message="suppressed")
        assert [c["action"] for c in companion.commands] == ["start", "stop"]
        companion.call_ended(4, "call-1")
        companion.call_started(4, "call-2")
        wait_for(lambda: len([c for c in companion.commands if c["action"] == "start"]) == 2, message="new call")
    finally:
        companion.close()


def test_a_reload_holds_the_recording_until_the_call_returns(service):
    automatic(service)
    companion = Companion(service.path)
    try:
        companion.call_started(4, "call-1")
        companion.started(4)
        row = wait_for(lambda: recording(service, 4))
        companion.call_ended(4, "call-1", "reloaded")
        wait_for(lambda: ("held", "reloaded") in events(service), message="hold")
        companion.call_started(4, "call-1b")
        wait_for(lambda: ("continued", None) in events(service), message="continue")
        assert [c["action"] for c in companion.commands] == ["start"]
        assert recording(service, 4)["path"] == row["path"]
    finally:
        companion.close()


def test_automatic_recording_is_off_until_the_user_turns_it_on(service):
    companion = Companion(service.path)
    try:
        companion.call_started(4, "call-1")
        wait_for(lambda: status(service)["meetings"])
        assert not companion.commands
        automatic(service)
        # Turning it on picks up the call already in progress.
        companion.started(4)
    finally:
        companion.close()


def test_a_refused_start_is_visible_and_not_retried(service):
    automatic(service)
    companion = Companion(service.path, answer=lambda _command: dict(ok=False, error="Tab capture refused"))
    key = ("browser-1", 4)
    try:
        companion.call_started(4, "call-1")
        wait_for(lambda: ("startFailed", "rejected") in events(service), message="startFailed")
        meeting = wait_for(lambda: status(service)["meetings"][0])
        assert meeting["error"] == "Tab capture refused" and not meeting["recording"]
        # The same call again, in snapshots and an event: none starts it again.
        companion.meeting(4, call="call-1", title="Again")
        companion.send(dict(type="callStarted", tabId=4, callId="call-1"))
        companion.meeting(4, call="call-1", title="Processed")
        wait_for(lambda: status(service)["meetings"][0]["title"] == "Processed", message="the snapshots processed")
        # A Start is queued in the same lock hold as the packet that decided it:
        # once those are processed and nothing is queued, every Start has asked.
        wait_for(lambda: not service._queues and not service.pending_starts, message="no Start in flight")
        assert [c["action"] for c in companion.commands] == ["start"]
        assert events(service).count(("startFailed", "rejected")) == 1
        assert service.policy.recording(key) is None
        # A new call in the tab is tried.
        companion.call_started(4, "call-2")
        wait_for(lambda: len(companion.commands) == 2, message="the new call's Start")
        assert companion.commands[1]["callGeneration"] == "call-2"
    finally:
        companion.close()


@pytest.mark.parametrize("answer", ["refused", "ok"])
def test_a_start_whose_native_start_failed_is_not_retried(service, monkeypatch, answer):
    """The native Start creates its session and then fails, so the recording
    finishes before the browser answers its Start: that answer (a refusal, or
    an ok for what already ended) must still be remembered for the call, not
    find nothing left to remember."""
    from cassini_talk.browser_capture import BrowserCapture

    original = BrowserCapture.start

    def failing(self, message, **fields):
        original(self, message, **fields)
        raise OSError("Could not prepare the recording storage")

    monkeypatch.setattr(BrowserCapture, "start", failing)
    automatic(service)
    key = ("browser-1", 4)
    opened = []

    def reply(packet):
        audio = Audio(service.path, start_packet("capture-1", request_id=packet["requestId"]))
        opened.append(audio.started)
        audio.close()
        # Its "finished" is handled (it is outside the policy, so it is in the
        # history) before the browser's refusal arrives.
        wait_for(lambda: any(e[0] == "recordingStopped" for e in events(service)), message="the native failure")
        return dict(ok=True) if answer == "ok" else dict(ok=False, error="Tab capture refused")

    outcome = ("recordingStarted", None) if answer == "ok" else ("startFailed", "rejected")
    companion = Companion(service.path, answer=reply)
    try:
        companion.call_started(4, "call-1")
        wait_for(lambda: outcome in events(service), message="the Start's outcome")
        assert opened[0]["type"] == "error"
        # The same call again, in unchanged snapshots: none starts it again.
        companion.meeting(4, call="call-1", title="Again")
        companion.meeting(4, call="call-1", title="Processed")
        wait_for(lambda: status(service)["meetings"][0]["title"] == "Processed", message="the snapshots processed")
        wait_for(lambda: not service._queues and not service.pending_starts, message="no Start in flight")
        assert [c["action"] for c in companion.commands] == ["start"]
        assert service.policy.recording(key) is None
        assert (key, "call-1") in service.policy.suppressed
    finally:
        companion.close()


class GatedStarts:
    """A companion answer that holds the Starts of some calls until released,
    then answers them ok (opening their audio with the host ask) or refused."""

    def __init__(self, service, *held):
        self.service, self.companion = service, None
        self.asked = {call: threading.Event() for call in held}
        self.release = {call: threading.Event() for call in held}
        self.outcome, self.late = {}, {}

    def __call__(self, packet):
        call = packet.get("callGeneration")
        if call in self.asked and self.outcome.get(call) == "admitted":
            # The browser opened the recording, then holds its answer.
            self._open(packet, call)
            self.asked[call].set()
            assert self.release[call].wait(BOUND), "the test never released this Start"
            return dict(ok=True)
        if call in self.asked:
            self.asked[call].set()
            assert self.release[call].wait(BOUND), "the test never released this Start"
            if self.outcome.get(call) == "refused":
                return dict(ok=False, error="Tab capture refused")
        self._open(packet, call)
        return dict(ok=True)

    def _open(self, packet, call):
        start = start_packet(f"capture-{call}", request_id=packet["requestId"])
        audio = Audio(self.service.path, start)
        if audio.started.get("type") == "error":
            self.late[call] = audio.started
            audio.close()
        else:
            self.companion.audio[packet["tabId"]] = audio


@pytest.mark.parametrize("answer", ["abandoned", "late"])
def test_a_failed_start_never_ends_the_tabs_next_recording(service, monkeypatch, answer):
    """Start A waits; A's call ends and call B starts; then A fails. A's cleanup
    must leave B's recording, which B's own callEnded then stops."""
    if answer == "late":
        # The browser answers the cancelled Start only after B is followed.
        monkeypatch.setattr("cassini_talk.browser_peer.BrowserPeer.abandon", lambda self, request_id: None)
    automatic(service)
    gate = GatedStarts(service, "call-1")
    gate.outcome["call-1"] = "refused"
    companion = gate.companion = Companion(service.path, answer=gate)
    key = ("browser-1", 4)
    try:
        companion.call_started(4, "call-1")
        assert gate.asked["call-1"].wait(BOUND)
        companion.call_ended(4, "call-1", "peersClosed")
        companion.call_started(4, "call-2")
        wait_for(lambda: (service.policy.recording(key) or {}).get("callId") == "call-2", message="B followed")
        gate.release["call-1"].set()
        audio = companion.started(4)
        assert audio.capture_id == "capture-call-2"
        row = wait_for(lambda: recording(service, 4))
        assert service.policy.recording(key)["callId"] == "call-2", "A's failure ended B"
        companion.call_ended(4, "call-2", "peersClosed")
        stop = wait_for(lambda: next((c for c in companion.commands if c.get("captureId") == audio.capture_id), None))
        assert stop["action"] == "stop" and stop["reason"] == "callEnded"
        saved(service, row["path"])
        assert service.policy.recording(key) is None and not recording(service)
        assert ("startFailed", "cancelled") in events(service)
    finally:
        gate.release["call-1"].set()
        companion.close()


@pytest.mark.parametrize("admitted", [False, True])
def test_a_delayed_retirement_never_stops_the_tabs_next_recording(service, monkeypatch, admitted):
    """Call 1 ends while its Start waits for the browser: the stop retires
    that Start, but the stopper's _launch is delayed past the browser's answer,
    call 2's Start and call 2's recording (however long: no timeout lets the
    key move on first). The retired Start sends its own retirement Stop before
    its key's runner starts call 2, and the late _launch sends nothing, so a
    tab-wide retirement Stop never ends call 2's recording. Once call 1's
    audio was admitted, the retirement sends no Stop: the call's own Stop
    names call 1's recording."""
    from cassini_talk.browser_service import BrowserService

    launch = BrowserService._launch
    release, delayed = threading.Event(), []

    def gated(self, submission, **options):
        if not submission.retire or delayed:
            return launch(self, submission, **options)

        def later():
            assert release.wait(BOUND), "the test never released the retirement"
            launch(self, submission, **options)

        delayed.append(threading.Thread(target=later, daemon=True))
        delayed[-1].start()
        return True

    monkeypatch.setattr(BrowserService, "_launch", gated)
    automatic(service)
    gate = GatedStarts(service, "call-1")
    if admitted:
        gate.outcome["call-1"] = "admitted"
    companion = gate.companion = Companion(service.path, answer=gate)
    key = ("browser-1", 4)
    try:
        companion.call_started(4, "call-1")
        assert gate.asked["call-1"].wait(BOUND)
        if admitted:
            wait_for(lambda: service.registry.get("capture-call-1"), message="call 1's recording admitted")
        companion.call_ended(4, "call-1", "peersClosed")
        wait_for(lambda: delayed, message="the retirement decided")
        companion.call_started(4, "call-2")
        wait_for(lambda: (service.policy.recording(key) or {}).get("callId") == "call-2", message="call 2 followed")
        gate.release["call-1"].set()  # The browser answers call 1's Start.

        def start_two():
            return next((c for c in companion.commands if c.get("callGeneration") == "call-2"), None)

        # The stopper's _launch is still held: the runner goes on regardless.
        second = wait_for(lambda: service.registry.get("capture-call-2"), message="call 2's recording")
        assert not release.is_set()
        commands = [c for c in companion.commands if c["type"] == "command"]
        index = commands.index(start_two())
        stops = [c for c in commands[:index] if c["action"] == "stop"]
        if admitted:
            assert [(c.get("captureId"), c["reason"]) for c in stops] == [("capture-call-1", "callEnded")]
        else:
            assert stops and "captureId" not in stops[0] and stops[0]["reason"] == "user"
        # The late _launch finds the retirement sent: it sends nothing now.
        release.set()
        delayed[0].join(BOUND)
        assert not delayed[0].is_alive()
        assert not second.finished and service.policy.recording(key)["callId"] == "call-2"
        assert (key, "call-2") not in service.policy.suppressed
        # Call 2's own end: the peer sends in order, so any Stop the late
        # _launch sent would come before this one.
        companion.call_ended(4, "call-2", "peersClosed")
        wait_for(lambda: next((c for c in companion.commands if c.get("captureId") == "capture-call-2"), None))
        commands = [c for c in companion.commands if c["type"] == "command"]
        after = [(c.get("captureId"), c["reason"]) for c in commands[index + 1 :] if c["action"] == "stop"]
        assert after == [("capture-call-2", "callEnded")], "something stopped call 2"
    finally:
        release.set()
        gate.release["call-1"].set()
        companion.close()


@pytest.mark.parametrize("quitting", [True, False])
def test_stop_all_stops_a_start_the_browser_admitted_but_has_not_answered(service, quitting):
    """A Start whose recording opened before Stop/Quit reached it: the stop
    queued behind it stops that recording before Stop/Quit is acknowledged,
    with one Stop that names it (no tab-wide retirement besides)."""
    automatic(service)
    gate = GatedStarts(service, "call-1")
    gate.outcome["call-1"] = "admitted"
    companion = gate.companion = Companion(service.path, answer=gate)
    try:
        companion.call_started(4, "call-1")
        assert gate.asked["call-1"].wait(BOUND)
        capture = wait_for(lambda: service.registry.get("capture-call-1"), message="the admitted capture")
        result = request("stop-all", path=service.path, quitting=quitting, generation=1)
        assert "error" not in result and capture.finished
        assert result["stoppedPaths"] == [str(capture.host.session.directory)]
        assert not [s for s in result["statuses"] if s.get("phase") in ("starting", "recording")]
        assert capture.end_reason == ("appQuit" if quitting else "user")
        stops = [(c.get("captureId"), c["reason"]) for c in companion.commands if c.get("action") == "stop"]
        assert stops == [("capture-call-1", "appQuit" if quitting else "user")]
    finally:
        gate.release["call-1"].set()
        companion.close()


@pytest.mark.parametrize("quitting", [True, False])
def test_stop_all_cancels_a_start_awaiting_admission(service, monkeypatch, quitting):
    """Stop and Quit reach an automatic Start the browser has not admitted yet:
    it is retired, its ask revoked, and the browser's late Start opens nothing."""
    if quitting:
        # Even when the browser keeps the cancelled Start's answer until after Quit.
        monkeypatch.setattr("cassini_talk.browser_peer.BrowserPeer.abandon", lambda self, request_id: None)
    automatic(service)
    gate = GatedStarts(service, "call-1")
    companion = gate.companion = Companion(service.path, answer=gate)
    try:
        companion.call_started(4, "call-1")
        assert gate.asked["call-1"].wait(BOUND)
        wait_for(lambda: any(s.get("phase") == "starting" for s in status(service)["statuses"]), message="starting")
        done = {}

        def stop():
            done["result"] = request("stop-all", path=service.path, quitting=quitting, generation=1)

        stopping = threading.Thread(target=stop, daemon=True)
        stopping.start()
        retire = wait_for(lambda: next((c for c in companion.commands if c["action"] == "stop"), None))
        assert retire["tabId"] == 4 and "captureId" not in retire
        # The browser now admits the Start it was asked for: too late.
        gate.release["call-1"].set()
        stopping.join(BOUND)
        result = done["result"]
        assert "error" not in result and result["stoppedPaths"] == []
        assert not [s for s in result["statuses"] if s.get("phase") in ("starting", "recording")]
        late = wait_for(lambda: gate.late.get("call-1"), message="the browser's late Start")
        assert late["type"] == "error", "the revoked ask admitted a late Start"
        assert not service.registry.live() and not service.pending_starts and not service._queues
        assert service.policy.recording(("browser-1", 4)) is None
    finally:
        gate.release["call-1"].set()
        companion.close()


@pytest.mark.parametrize("quitting", [True, False])
def test_stop_all_cancels_a_start_decided_but_not_yet_submitted(service, monkeypatch, quitting):
    """Stop/Quit lands between the policy deciding an automatic Start and that
    Start's runner being launched: the Start is already queued (decided and
    queued in one lock hold), so the stop cancels it. Nothing reaches the
    browser, nothing records after Stop/Quit, and a hang-up finds nothing."""
    from cassini_talk.browser_service import BrowserService

    automatic(service)
    key = ("browser-1", 4)
    held, release, decided = threading.Event(), threading.Event(), {}
    launch = BrowserService._launch

    def gated(self, submission, **options):
        starts = [a for job in submission.jobs for a in job.actions if a.action == "start"]
        if starts and not held.is_set():
            decided["serial"] = starts[0].serial
            held.set()
            assert release.wait(BOUND), "the test never released the Start's submission"
        return launch(self, submission, **options)

    monkeypatch.setattr(BrowserService, "_launch", gated)
    companion = Companion(service.path)
    try:
        companion.meeting(4)
        wait_for(lambda: status(service)["meetings"], message="the meeting")
        # One packet, one decision: nothing after it could start the call again.
        companion.send(dict(type="callStarted", tabId=4, callId="call-1"))
        assert held.wait(BOUND), "the policy never decided the Start"
        done = {}

        def stop():
            done["result"] = request("stop-all", path=service.path, quitting=quitting, generation=1)

        stopping = threading.Thread(target=stop, daemon=True)
        stopping.start()
        # Stop/Quit decided while the Start's submission is paused: it cancels the queued Start.
        wait_for(lambda: decided["serial"] in service._cancelled, message="the queued Start cancelled")
        assert service.policy.recording(key) is None
        release.set()
        stopping.join(BOUND)
        result = done["result"]
        assert "error" not in result and result["stoppedPaths"] == []
        assert not [s for s in result["statuses"] if s.get("phase") in ("starting", "recording")]
        assert not [c for c in companion.commands if c["action"] == "start"], "a cancelled Start reached the browser"
        assert not service.registry.live() and not service.pending_starts and not service._queues
        # The hang-up after Stop/Quit has nothing left to stop, and nothing recorded meanwhile.
        companion.call_ended(4, "call-1", "peersClosed")
        wait_for(lambda: ("callEnded", "peersClosed") in events(service), message="the hang-up")
        assert not service.registry.values() and not recording(service)
        assert not [c for c in companion.commands if c["action"] == "start"]
    finally:
        release.set()
        companion.close()


def test_a_hang_up_stops_its_own_recording_not_the_tabs_previous_one_still_saving(service, monkeypatch):
    """Recording A of a tab is still publishing when call B starts in that tab.
    B's hang-up stops B by its capture id, never A; and a Stop naming A's
    recording leaves B, which the policy keeps following."""
    from concurrent.futures import Future

    from cassini_talk import library_publication

    held = []

    def submit(session, *, cancel=None):
        held.append(future := Future())
        return future

    monkeypatch.setattr(library_publication, "root_for", lambda directory: Path(directory).parent)
    monkeypatch.setattr(library_publication, "submit_stopped", submit)
    automatic(service)
    companion = Companion(service.path)
    key = ("browser-1", 4)
    try:
        companion.call_started(4, "call-1")
        first = companion.started(4)
        first.remote(loud=True, ms=1200)
        wait_for(lambda: service.policy.recordings[key].remote_speech, message="remote speech")
        a = service.registry.get(first.capture_id)
        companion.call_ended(4, "call-1", "peersClosed")
        wait_for(lambda: held, message="A publishing")
        wait_for(lambda: 4 not in companion.audio, message="A's audio link closed")
        companion.call_started(4, "call-2")
        second = companion.started(4)
        b = service.registry.get(second.capture_id)
        wait_for(lambda: recording(service, 4), message="B recording")
        assert a.stopping and not a.finished and service.registry.for_key(key) is a, "A is still saving"
        b_serial = service.policy.serial(key)
        assert b.policy_serial == b_serial
        # A Stop naming the saving recording A: B records on, still followed.
        assert "error" not in request("stop", path=service.path, id=f"capture:{first.capture_id}")
        assert not b.stopping and service.policy.serial(key) == b_serial
        assert not [c for c in companion.commands if c.get("captureId") == second.capture_id]
        companion.call_ended(4, "call-2", "peersClosed")
        stop = wait_for(lambda: next((c for c in companion.commands if c.get("captureId") == second.capture_id), None))
        assert stop["action"] == "stop" and stop["reason"] == "callEnded"
        wait_for(lambda: b.stopping or b.finished, message="B stopped")
        assert service.policy.recording(key) is None
        wait_for(lambda: not recording(service, 4), message="nothing recording in the tab")
        assert sum(c.get("captureId") == first.capture_id for c in companion.commands) == 2  # its own, and A's Stop
    finally:
        for future in held:
            if not future.done():
                future.set_result(None)
        companion.close()


def test_a_start_whose_answer_is_lost_with_the_control_link_stays_followed(service):
    """The browser admits a Start, then its control link drops before the
    answer: the recording runs on, followed by the policy, and the ended-call
    snapshot after the reconnect stops it."""
    automatic(service)
    links = []

    def answer(packet):
        links.append(Audio(service.path, start_packet("capture-unanswered", request_id=packet["requestId"])))
        companion.close()  # The control link drops before the browser answers.
        return dict(ok=True)

    companion = Companion(service.path, answer=answer)
    key = ("browser-1", 4)
    try:
        companion.call_started(4, "call-1")
        wait_for(lambda: not status(service)["browsers"], message="the control link gone")
        outcome = wait_for(
            lambda: next((e for e in events(service) if e[0] in ("recordingStarted", "startFailed")), None),
            message="the Start's outcome",
        )
        assert outcome == ("recordingStarted", None)
        capture = service.registry.get("capture-unanswered")
        assert not capture.finished and service.policy.recording(key)["callId"] == "call-1"
        again = Companion(service.path)
        try:
            again.meeting(4)  # The call ended while the link was down.
            stop = wait_for(lambda: next((c for c in again.commands if c["action"] == "stop"), None))
            assert stop["captureId"] == "capture-unanswered" and stop["reason"] == "callEnded"
            wait_for(lambda: capture.finished, message="the recording stopped")
            assert service.policy.recording(key) is None and not service.registry.live()
        finally:
            again.close()
    finally:
        companion.close()
        for link in links:
            link.close()


def test_a_reload_continuation_resumes_lost_audio_in_the_returning_call(service):
    """Reload, then the call returns with a new id: the recording continues in
    it, so a later audio loss is asked to resume, and resumes, in that call."""

    def answer(packet):
        if "resumeCapture" in packet:
            return dict(ok=True)  # the browser opens its own native resume below
        start = start_packet(f"capture-{packet['tabId']}", request_id=packet["requestId"])
        start["callGeneration"] = packet["callGeneration"]
        companion.audio[packet["tabId"]] = Audio(service.path, start)
        return dict(ok=True)

    automatic(service)
    companion = Companion(service.path, capabilities=("calls-v2", "sender-me-v1", "resume-capture-v1"), answer=answer)
    try:
        companion.call_started(4, "call-1")
        audio = companion.started(4)
        audio.remote(loud=True, ms=300)
        row = wait_for(lambda: recording(service, 4))
        capture = service.registry.get(audio.capture_id)
        companion.call_ended(4, "call-1", "reloaded")
        wait_for(lambda: ("held", "reloaded") in events(service), message="hold")
        companion.call_started(4, "call-1b")
        wait_for(lambda: ("continued", None) in events(service), message="continue")
        wait_for(lambda: capture.call_generation == "call-1b", message="the returning call adopted")
        audio.close()
        wait_for(lambda: capture.browser_lost, message="system/lost")
        companion.send(dict(type="status", recording=False))
        ask = wait_for(lambda: next((c for c in companion.commands if "resumeCapture" in c), None))
        assert ask["callGeneration"] == "call-1b" and ask["resumeCapture"]["captureId"] == audio.capture_id
        resumed = Audio(
            service.path,
            dict(
                type="resume",
                version=1,
                independent=True,
                captureId=audio.capture_id,
                timelineOriginMs=capture.origin_ms,
                callGeneration="call-1b",
                features=["source-outcomes-v1", "resume-capture-v1"],
                requestId=ask["requestId"],
                title="Meeting",
            ),
        )
        assert resumed.started["resumed"] is True and resumed.started["path"] == row["path"]
        resumed.remote("them-again", loud=True, ms=300)
        wait_for(lambda: not capture.browser_lost, message="browser/restored")
        assert [c["action"] for c in companion.commands if "resumeCapture" not in c] == ["start"]
        resumed.close()
    finally:
        companion.close()


def test_the_popups_record_request_is_answered_then_recorded(service):
    companion = Companion(service.path)
    try:
        companion.meeting(4)
        wait_for(lambda: status(service)["meetings"])
        companion.send(dict(type="recordRequest", requestId="popup-1", action="start", tabId=4))
        reply = wait_for(lambda: next((c for c in companion.commands if c["type"] == "recordRequestResult"), None))
        assert reply == dict(type="recordRequestResult", requestId="popup-1", ok=True)
        companion.started(4)
        row = wait_for(lambda: recording(service, 4))
        assert not row["automatic"]
        companion.send(dict(type="recordRequest", requestId="popup-2", action="start", tabId=4))
        busy = wait_for(lambda: next((c for c in companion.commands if c.get("requestId") == "popup-2"), None))
        assert busy["ok"] is False and busy["code"] == "busy"
    finally:
        companion.close()


@pytest.mark.parametrize("delay", ["arrives late", "runs late"])
def test_a_delayed_popup_stop_never_stops_the_tabs_next_recording(service, monkeypatch, delay):
    """The popup's Stop names recording A. It arrives after A's call ended and
    call B started (arrives late), or it is accepted while A runs and carried
    out only after that (runs late): either way B keeps recording and call B
    is not suppressed."""
    gate, done = threading.Event(), threading.Event()
    if delay == "runs late":
        original = service._record_request

        def gated(*arguments):
            try:
                assert gate.wait(BOUND), "the test never released the popup's Stop"
                original(*arguments)
            finally:
                done.set()

        monkeypatch.setattr(service, "_record_request", gated)
    automatic(service)
    companion = Companion(service.path)
    key = ("browser-1", 4)
    stop_a = dict(type="recordRequest", requestId="popup-stop-a", action="stop", tabId=4)
    try:
        companion.call_started(4, "call-1")
        first = companion.started(4)
        row_a = wait_for(lambda: recording(service, 4))
        first.remote(loud=True, ms=1200)
        stop_a["captureId"] = first.capture_id
        if delay == "runs late":
            companion.send(stop_a)  # Accepted now; the call signals after it are handled first.
        companion.call_ended(4, "call-1", "peersClosed")
        saved(service, row_a["path"])
        companion.call_started(4, "call-2")
        second = wait_for(lambda: (a := companion.audio.get(4)) is not first and a, message="B's audio")
        row_b = wait_for(lambda: (r := recording(service, 4)) and r["path"] != row_a["path"] and r)
        if delay == "arrives late":
            companion.send(stop_a)
            reply = wait_for(
                lambda: next((c for c in companion.commands if c.get("requestId") == "popup-stop-a"), None)
            )
            assert reply["ok"] is False and reply["code"] == "gone"
        else:
            gate.set()
            assert done.wait(BOUND)
            reply = wait_for(
                lambda: next((c for c in companion.commands if c.get("requestId") == "popup-stop-a"), None)
            )
            assert reply["ok"] is True  # Accepted while A ran; carried out, it finds A ended.
        wait_for(lambda: not service._queues, message="no stop queued")
        assert not [c for c in companion.commands if c.get("captureId") == second.capture_id]
        assert recording(service, 4)["path"] == row_b["path"]
        assert service.policy.recording(key)["callId"] == "call-2"
        assert (key, "call-2") not in service.policy.suppressed
    finally:
        gate.set()
        companion.close()


@pytest.mark.parametrize("named", ["by its announced capture", "before the browser announced it"])
def test_a_popup_stop_while_the_browser_capture_is_starting_stops_it(service, named):
    """The popup shows "Preparing browser capture…" and offers Stop: the
    browser has announced the recording's capture (or not even that yet), but
    its audio has not opened here. The Stop is that Start's: it is accepted,
    the browser is told to stop it, nothing records, and the call is not
    recorded automatically again."""
    asked, release = threading.Event(), threading.Event()

    def answer(packet):
        if named == "by its announced capture":
            session = dict(tabId=4, recording=True, captureId="capture-early")
            companion.send(dict(type="status", recording=True, sessions=[session]))
        asked.set()
        assert release.wait(BOUND), "the test never released the Start"
        return dict(ok=False, error="Recording could not start.")

    automatic(service)
    companion = Companion(service.path, answer=answer)
    key = ("browser-1", 4)
    stop = dict(type="recordRequest", requestId="popup-stop", action="stop", tabId=4)
    if named == "by its announced capture":
        stop["captureId"] = "capture-early"
    try:
        companion.call_started(4, "call-1")
        assert asked.wait(BOUND)
        assert service.registry.get("capture-early") is None  # Its audio has not opened here.
        companion.send(stop)  # After the status above on the same link: handled after it.
        reply = wait_for(lambda: next((c for c in companion.commands if c.get("requestId") == "popup-stop"), None))
        assert reply == dict(type="recordRequestResult", requestId="popup-stop", ok=True)
        retire = wait_for(lambda: next((c for c in companion.commands if c.get("action") == "stop"), None))
        assert retire["tabId"] == 4 and retire["reason"] == "user"
        assert (key, "call-1") in service.policy.suppressed
        release.set()
        wait_for(lambda: not service._queues and not service.pending_starts, message="the Start retired")
        assert service.policy.recording(key) is None and recording(service, 4) is None
        assert len([c for c in companion.commands if c.get("action") == "start"]) == 1
    finally:
        release.set()
        companion.close()


def test_a_popup_stop_for_an_abandoned_start_never_stops_the_next_calls_start(service):
    """Call 1 ends while its Start is still in the browser: the service
    retires it and stops waiting. Call 2 starts and its Start is asked. The
    popup's Stop for call 1's Start (no capture yet, so no captureId) arrives
    now: the browser may still hold call 1's Start, so the Stop is refused,
    and call 2's Start goes on, its call not suppressed."""
    asked = {"call-1": threading.Event(), "call-2": threading.Event()}
    release = threading.Event()

    def answer(packet):
        asked[packet["callGeneration"]].set()
        assert release.wait(BOUND), "the test never released the Start"
        return dict(ok=False, error="Recording could not start.")

    automatic(service)
    companion = Companion(service.path, answer=answer)
    key = ("browser-1", 4)
    try:
        companion.call_started(4, "call-1")
        assert asked["call-1"].wait(BOUND)
        first = next(c for c in companion.commands if c.get("action") == "start")
        companion.call_ended(4, "call-1", "peersClosed")
        wait_for(
            lambda: first["requestId"] in next(iter(service.peers.values())).unanswered, message="call 1 abandoned"
        )
        companion.call_started(4, "call-2")
        assert asked["call-2"].wait(BOUND)
        second = next(c for c in companion.commands if c.get("callGeneration") == "call-2")
        assert service.pending_starts[key]["request_id"] == second["requestId"]
        companion.send(dict(type="recordRequest", requestId="popup-stop", action="stop", tabId=4))
        reply = wait_for(lambda: next((c for c in companion.commands if c.get("requestId") == "popup-stop"), None))
        assert reply["ok"] is False and reply["code"] == "gone"
        pending = service.pending_starts[key]
        assert pending["request_id"] == second["requestId"] and not pending["cancelled"]
        assert (key, "call-2") not in service.policy.suppressed
        assert service.policy.recording(key)["callId"] == "call-2"
        # Nothing was told to stop since call 2's Start was asked.
        after = companion.commands[companion.commands.index(second) + 1 :]
        assert not [c for c in after if c.get("action") == "stop"]
    finally:
        release.set()
        companion.close()


@pytest.mark.parametrize("joined", ["while recording", "while starting"])
def test_a_record_before_joining_resumes_lost_audio_in_the_call_it_adopted(service, joined):
    """Record before joining: the Start names no call and the browser records
    under its document's identity. The call then starts (while the recording
    runs, or while its Start still waits for the browser): the recording
    adopts it, so after an audio loss it is asked to resume in that call, and
    the resumed audio restores the browser source."""
    asked, release = threading.Event(), threading.Event()

    def answer(packet):
        if "resumeCapture" in packet:
            return dict(ok=True)  # the browser opens its own native resume below
        asked.set()
        if joined == "while starting":
            assert release.wait(BOUND), "the test never released the Start"
        start = start_packet("capture-early", request_id=packet["requestId"])
        start["callGeneration"] = packet.get("callGeneration", "doc-1")
        companion.audio[packet["tabId"]] = Audio(service.path, start)
        return dict(ok=True)

    companion = Companion(service.path, capabilities=("calls-v2", "sender-me-v1", "resume-capture-v1"), answer=answer)
    key = ("browser-1", 4)
    try:
        companion.meeting(4)  # Not joined yet: no call.
        meeting = wait_for(lambda: status(service)["meetings"])[0]["id"]
        started = threading.Thread(target=request, args=("start",), kwargs=dict(path=service.path, id=meeting))
        started.start()
        assert asked.wait(BOUND)
        assert "callGeneration" not in companion.commands[0]
        if joined == "while recording":
            started.join(BOUND)
            audio = companion.started(4)
            assert service.registry.get(audio.capture_id).call_generation == "doc-1"
        companion.call_started(4, "call-1")
        wait_for(lambda: (service.policy.recording(key) or {}).get("callId") == "call-1", message="adopted")
        release.set()
        started.join(BOUND)
        assert not started.is_alive()
        audio = companion.started(4)
        capture = service.registry.get(audio.capture_id)
        wait_for(lambda: capture.call_generation == "call-1", message="the capture adopted the call")
        audio.remote(loud=True, ms=300)
        row = wait_for(lambda: recording(service, 4))
        audio.close()
        wait_for(lambda: capture.browser_lost, message="system/lost")
        companion.send(dict(type="status", recording=False))
        ask = wait_for(lambda: next((c for c in companion.commands if "resumeCapture" in c), None))
        assert ask["callGeneration"] == "call-1" and ask["resumeCapture"]["captureId"] == audio.capture_id
        resumed = Audio(
            service.path,
            dict(
                type="resume",
                version=1,
                independent=True,
                captureId=audio.capture_id,
                timelineOriginMs=capture.origin_ms,
                callGeneration="call-1",
                features=["source-outcomes-v1", "resume-capture-v1"],
                requestId=ask["requestId"],
                title="Meeting",
            ),
        )
        assert resumed.started["resumed"] is True and resumed.started["path"] == row["path"]
        resumed.remote("them-again", loud=True, ms=300)
        wait_for(lambda: not capture.browser_lost, message="browser/restored")
        assert not capture.automatic and recording(service, 4)["path"] == row["path"]
        resumed.close()
    finally:
        release.set()
        companion.close()


def test_native_starts_need_the_hosts_ask_or_the_popups_whole_tab_grant(service):
    unasked = Audio(service.path, start_packet("stray", request_id="nobody-asked"))
    try:
        assert unasked.started["type"] == "error"
    finally:
        unasked.close()
    # The companion's popup "Record the whole tab": a legacy, non-independent Start.
    whole_tab = Audio(
        service.path,
        dict(type="start", version=1, title="Meeting", features=[], callGeneration="doc-1"),
    )
    try:
        assert whole_tab.started["type"] == "started"
        row = wait_for(lambda: recording(service))
        assert row["id"].startswith("capture:") and not row["automatic"]
        assert not [t for t in Tap.instances if t.kind == "microphone"]
        # Its Stop names no identity either: it saves the recording all the same.
        whole_tab.send(dict(type="track", id="tab", label="Tab audio", kind="tab", sampleRate=48000, channels=2))
        pcm = base64.b64encode(b"\x01\x00" * 2 * 4800).decode()
        whole_tab.send(dict(type="audio", id="tab", sequence=0, offsetMs=0, pcm=pcm))
        assert whole_tab.send(dict(type="stop", reason="user"))["type"] == "stopped"
        manifest = json.loads((Path(row["path"]) / "session.json").read_text())
        assert manifest["state"] == "completed", manifest.get("problem")
    finally:
        whole_tab.close()


def test_losing_browser_audio_keeps_the_recording_on_the_computers_sound(service):
    companion = Companion(service.path)
    try:
        companion.meeting(4)
        meeting = wait_for(lambda: status(service)["meetings"])[0]["id"]
        request("start", path=service.path, id=meeting)
        audio = companion.started(4)
        audio.remote()
        audio.close()
        wait_for(lambda: [t for t in Tap.instances if t.kind == "system"], message="system sound")
        assert recording(service, 4)
    finally:
        companion.close()


def test_a_lost_audio_link_is_asked_once_to_resume_into_the_same_folder(service):
    """D52.5: the companion released the tab while its call goes on; one resume
    ask per loss and control connection, attached by a native resume (D52.3c)."""

    def answer(packet):
        if "resumeCapture" in packet:
            return dict(ok=True)  # the browser opens its own native resume below
        start = start_packet(f"capture-{packet['tabId']}", request_id=packet["requestId"])
        start["callGeneration"] = packet["callGeneration"]  # the companion names the call it records
        companion.audio[packet["tabId"]] = Audio(service.path, start)
        return dict(ok=True)

    automatic(service)
    companion = Companion(service.path, capabilities=("calls-v2", "sender-me-v1", "resume-capture-v1"), answer=answer)
    try:
        companion.call_started(4, "call-1")
        audio = companion.started(4)
        audio.remote(loud=True, ms=300)
        row = wait_for(lambda: recording(service, 4))
        capture = service.registry.get(audio.capture_id)
        audio.close()
        wait_for(lambda: capture.browser_lost, message="system/lost")
        companion.send(dict(type="status", recording=False))
        ask = wait_for(lambda: next((c for c in companion.commands if "resumeCapture" in c), None))
        lost = next(e for e in capture.host.session.manifest["events"] if e.get("reason") == "lost")
        assert ask["action"] == "start" and ask["tabId"] == 4 and ask["callGeneration"] == "call-1"
        assert ask["resumeCapture"] == dict(
            captureId=audio.capture_id, timelineOriginMs=capture.origin_ms, lostAtMs=lost["atMs"]
        )
        companion.send(dict(type="status", recording=False))
        companion.send(dict(type="meetings", meetings=list(companion.rows.values())))
        wait_for(lambda: ("resumeAsked", None) in events(service))
        assert sum("resumeCapture" in c for c in companion.commands) == 1, "one ask per loss and connection"
        resumed = Audio(
            service.path,
            dict(
                type="resume",
                version=1,
                independent=True,
                captureId=audio.capture_id,
                timelineOriginMs=capture.origin_ms,
                callGeneration="call-1",
                features=["source-outcomes-v1", "resume-capture-v1"],
                requestId=ask["requestId"],
                title="Meeting",
            ),
        )
        assert resumed.started["resumed"] is True and resumed.started["path"] == row["path"]
        resumed.remote("them-again", loud=True, ms=300)
        wait_for(lambda: not capture.browser_lost, message="browser/restored")
        assert recording(service, 4)["path"] == row["path"]
        resumed.close()
    finally:
        companion.close()


@pytest.mark.parametrize("call", ["hooked later", "joined later"])
def test_a_rejected_record_is_resumed_into_the_same_folder_in_its_call(service, call):
    """The browser refuses the user's Record: The others come from the
    computer's sound, in a recording that names the tab's call (or adopts the
    call the tab joins later). Once the meeting's hook is ready in that call,
    the browser is asked to resume it, and the resumed audio lands in the same
    folder and restores the browser source."""

    def answer(packet):
        if "resumeCapture" in packet:
            return dict(ok=True)  # the browser opens its own native resume below
        return dict(ok=False, error="Tab capture refused")

    companion = Companion(service.path, capabilities=("calls-v2", "sender-me-v1", "resume-capture-v1"), answer=answer)
    key = ("browser-1", 4)
    try:
        if call == "hooked later":
            companion.meeting(4, call="call-1", hook="loading")
        else:
            companion.meeting(4)  # Not joined yet: no call.
        meeting = wait_for(lambda: status(service)["meetings"])[0]["id"]
        request("start", path=service.path, id=meeting)
        capture = wait_for(lambda: service.registry.for_key(key), message="the computer's sound recording")
        assert capture.route == "system" and capture.browser_lost
        assert [c["action"] for c in companion.commands if c["type"] == "command"] == ["start"]
        if call == "hooked later":
            assert capture.call_generation == "call-1"
            companion.meeting(4, call="call-1")  # The hook is ready now.
        else:
            assert capture.call_generation is None
            companion.call_started(4, "call-1")
            wait_for(lambda: capture.call_generation == "call-1", message="the call adopted")
        ask = wait_for(lambda: next((c for c in companion.commands if "resumeCapture" in c), None))
        assert ask["callGeneration"] == "call-1" and ask["resumeCapture"]["captureId"] == capture.capture_id
        assert ask["captureLocal"] is True  # Me joins from the page sender.
        path = str(capture.host.session.directory)
        resumed = Audio(
            service.path,
            dict(
                type="resume",
                version=1,
                independent=True,
                captureId=capture.capture_id,
                timelineOriginMs=capture.origin_ms,
                callGeneration="call-1",
                features=["source-outcomes-v1", "resume-capture-v1"],
                requestId=ask["requestId"],
                title="Meeting",
            ),
        )
        assert resumed.started["resumed"] is True and resumed.started["path"] == path
        resumed.remote("them-again", loud=True, ms=300)
        wait_for(lambda: not capture.browser_lost, message="browser/restored")
        assert recording(service, 4)["path"] == path and not capture.finished
        resumed.close()
    finally:
        companion.close()


def test_stopping_a_saving_fallback_again_never_cancels_the_next_calls_start(service):
    """The browser refuses the user's Record, so it records the computer's
    sound (a recording without a browser capture). The user stops it; while it
    is still saving, the tab's next call starts automatically and its Start
    awaits the browser's admission. A second Stop of the saving recording (a
    repeated stop-all of its folder) must send the browser nothing: a tab-wide
    Stop would cancel the next call's Start, losing its recording."""
    asked, release = threading.Event(), threading.Event()
    gate = dict(companion=None)

    def answer(packet):
        if packet.get("callGeneration") != "call-2":
            return dict(ok=False, error="Tab capture refused")
        asked.set()
        assert release.wait(BOUND), "the test never released call 2's Start"
        start = start_packet("capture-call-2", request_id=packet["requestId"])
        gate["companion"].audio[packet["tabId"]] = Audio(service.path, start)
        return dict(ok=True)

    companion = gate["companion"] = Companion(service.path, answer=answer)
    key = ("browser-1", 4)
    finishes = []
    try:
        companion.meeting(4)  # Not joined yet: no call.
        meeting = wait_for(lambda: status(service)["meetings"])[0]["id"]
        request("start", path=service.path, id=meeting)
        first = wait_for(lambda: service.registry.for_key(key), message="the computer's sound recording")
        assert first.route == "system"
        path = str(first.host.session.directory)
        # Its saving is held: it stays live, saving, until the test lets it finish.
        first._finish_stop = lambda: finishes.append(type(first)._finish_stop.__get__(first))
        request("stop-all", path=service.path, directory=path)
        wait_for(lambda: finishes, message="the first recording saving")
        assert first in service.registry.live() and first.stopping
        automatic(service)
        companion.call_started(4, "call-2")
        assert asked.wait(BOUND)
        commands = [c for c in companion.commands if c["type"] == "command"]
        start = next(c for c in commands if c.get("callGeneration") == "call-2")
        request("stop-all", path=service.path, directory=path)
        release.set()
        second = wait_for(lambda: service.registry.get("capture-call-2"), message="call 2's recording")
        commands = [c for c in companion.commands if c["type"] == "command"]
        after = [c for c in commands[commands.index(start) + 1 :] if c["action"] == "stop"]
        assert after == [], "a repeated Stop of the saving recording reached the browser"
        assert not second.finished and service.policy.recording(key)["callId"] == "call-2"
        # The registry can expose the capture before its status row is ready.
        row = wait_for(lambda: recording(service, 4), message="call 2's recording status")
        assert row["path"] != path
    finally:
        release.set()
        for finish in finishes:
            finish()
        companion.close()


def test_a_resume_for_an_unknown_recording_is_refused_and_opens_nothing(service):
    refused = Audio(
        service.path,
        dict(
            type="resume",
            version=1,
            independent=True,
            captureId="nobody",
            timelineOriginMs=1,
            callGeneration="call-1",
            features=["resume-capture-v1"],
        ),
    )
    assert refused.started["type"] == "error"
    assert not service.registry.values()
    refused.close()


def test_the_control_link_dropping_stops_nothing(service):
    automatic(service)
    companion = Companion(service.path)
    companion.call_started(4, "call-1")
    companion.started(4)
    row = wait_for(lambda: recording(service, 4))
    companion.close()
    wait_for(lambda: not status(service)["browsers"], message="peer gone")
    assert recording(service)["path"] == row["path"]
    again = Companion(service.path)
    try:
        again.call_started(4, "call-1")
        wait_for(lambda: status(service)["meetings"])
        assert not again.commands, "the reconnected browser's call is already recorded"
    finally:
        again.close()


def test_discard_stops_a_live_recording_and_flags_it_for_the_trash(service):
    companion = Companion(service.path)
    try:
        companion.meeting(4)
        meeting = wait_for(lambda: status(service)["meetings"])[0]["id"]
        request("start", path=service.path, id=meeting)
        companion.started(4)
        row = wait_for(lambda: recording(service, 4))
        request("discard", path=service.path, directory=row["path"])
        wait_for(lambda: saved(service, row["path"]).get("discard"), message="discard flag")
    finally:
        companion.close()


def test_the_app_link_receives_state_diffs_and_gates_automatic_recording(tmp_path):
    from cassini_talk.browser_service import BrowserService
    from cassini_talk.call_history import CallHistory

    browser = BrowserService(
        tmp_path / "config.json",
        capture_parent=tmp_path / "library",
        tap_factory=Tap,
        history=CallHistory(tmp_path / "history.jsonl"),
        require_application=True,
    )
    path = tmp_path / "s/browser.sock"
    ready = threading.Event()
    worker = threading.Thread(target=browser.serve, args=(path, ready), daemon=True)
    worker.start()
    assert ready.wait(10)
    try:
        request("configure", path=path, autoRecord=True)
        assert not browser.policy.auto, "nothing records automatically without an attached app"
        with connect(path, timeout=10) as connection, connection.makefile("rwb") as stream:
            send_packet(stream, dict(role="application", active=True, generation=1))
            assert read_packet(stream) == dict(ready=True, protocol=PROTOCOL)
            first = read_packet(stream)
            assert first["type"] == "state" and first["changed"]["autoRecord"] is True
            wait_for(lambda: browser.policy.auto, message="auto on")
            request("configure", path=path, autoRecord=False)
            change = read_packet(stream)
            assert change["changed"]["autoRecord"] is False and "identity" not in change["changed"]
            request("configure", path=path, autoRecord=True)
            read_packet(stream)
            send_packet(stream, dict(active=False, generation=2))
            wait_for(lambda: not browser.policy.auto, message="inactive app pauses automatic recording")
    finally:
        browser.close()
        worker.join(10)


def test_an_app_attaching_across_a_stop_never_sees_the_recording_again(tmp_path):
    """The app attaches while a recording runs; its first state is taken, then
    the recording is stopped before that state is sent. The push worker's
    newer state (stopped) must not reach the app before the older one: the app
    trusts push order, so the row would return to Recording and stay there
    once nothing live pushes again."""
    from browser_fixture import close_private, serve_private

    browser, worker = serve_private(tmp_path)
    companion = Companion(browser.path)
    original = browser.snapshot
    armed, taken, release = threading.Event(), threading.Event(), threading.Event()
    pushes, sent = [], threading.Condition()
    push = browser._push

    def gated():
        snapshot = original()
        if armed.is_set() and threading.current_thread().name == "ct-brw-conn" and not taken.is_set():
            taken.set()  # The app's first state, taken while the recording runs.
            assert release.wait(BOUND), "the test never released the app's first state"
        return snapshot

    def recorded(application, snapshot):
        push(application, snapshot)
        with sent:
            pushes.append((threading.current_thread().name, snapshot))
            sent.notify_all()

    def live(snapshot, path):
        return any(s.get("recording") and s.get("path") == path for s in snapshot["statuses"])

    class Watched:
        """The push lock, noting a pusher that waits for it."""

        def __init__(self):
            self.lock, self.contended = threading.Lock(), threading.Event()

        def __enter__(self):
            if not self.lock.acquire(blocking=False):
                self.contended.set()
                self.lock.acquire()

        def __exit__(self, *_):
            self.lock.release()

    watched = Watched()
    browser._push_lock = watched
    browser.snapshot, browser._push = gated, recorded
    try:
        companion.meeting(4)
        meeting = wait_for(lambda: status(browser)["meetings"])[0]["id"]
        request("start", path=browser.path, id=meeting)
        companion.started(4)
        row = wait_for(lambda: recording(browser, 4))
        armed.set()
        with connect(browser.path, timeout=BOUND) as connection, connection.makefile("rwb") as stream:
            send_packet(stream, dict(role="application", active=True, generation=1))
            assert read_packet(stream) == dict(ready=True, protocol=PROTOCOL)
            assert taken.wait(BOUND)
            request("stop-all", path=browser.path, directory=row["path"])
            # The worker has pushed the stopped state, or waits for the app's first one.
            wait_for(
                lambda: (
                    watched.contended.is_set()
                    or any(n == "ct-brw-push" and not live(s, row["path"]) for n, s in pushes)
                ),
                message="the worker pushing the stop",
            )
            release.set()
            with sent:
                assert sent.wait_for(
                    lambda: (
                        any(n == "ct-brw-conn" for n, _ in pushes)
                        and any(n == "ct-brw-push" and not live(s, row["path"]) for n, s in pushes)
                    ),
                    BOUND,
                )
            browser.close()  # The app's link ends: everything sent is read below.
            seen = {}
            states = []
            while (packet := read_packet(stream)) is not None:
                seen.update(packet["changed"])
                states.append(live(seen, row["path"]))
        assert states and states[0] is True, "the app's first state is the one taken while recording"
        assert not states[-1], "the stopped recording came back as Recording"
        assert states == sorted(states, reverse=True), "the app saw the recording again after its stop"
    finally:
        release.set()
        companion.close()
        close_private(browser, worker)


def test_the_pipewire_fallback_records_a_browser_call_without_the_companion(service, monkeypatch):
    from cassini_talk import call_policy

    monkeypatch.setattr(call_policy, "FALLBACK_START_MS", 50)
    automatic(service)
    service.pipewire_changed(True, True)
    row = wait_for(lambda: recording(service), message="fallback recording")
    assert row["route"] == "pipewire" and row["automatic"]
    wait_for(lambda: {t.kind for t in Tap.instances} >= {"microphone", "system"}, message="both native sides")
    wait_for(lambda: ("fallbackStarted", None) in events(service), message="fallbackStarted")
    # The companion's own signal supersedes the fallback: it is stopped and discarded.
    companion = Companion(service.path)
    try:
        companion.call_started(4, "call-1")
        companion.started(4)
        wait_for(lambda: saved(service, row["path"]).get("discard"), message="superseded fallback discarded")
    finally:
        companion.close()


def test_shared_control_host_vectors():
    # The runner validates against the JSON schemas; meson treats these as optional too.
    pytest.importorskip("jsonschema")
    pytest.importorskip("rfc3339_validator")
    root = Path(__file__).resolve().parents[1]
    runner = root / "browser-protocol/conformance/control/run.py"
    result = subprocess.run(
        [sys.executable, str(runner), str(root / "browser-extension/control_host.py")],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    count = len(json.loads(runner.with_name("vectors.json").read_text()))
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{count} passed, 0 failed" in result.stdout
