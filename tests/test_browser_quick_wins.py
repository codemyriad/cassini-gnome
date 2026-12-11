# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1440: browser integration quick wins.

1. Strict call proof (a page probe in every tab, twice a second) is asked for
   only while it can admit a recording: automatic recording on, an app
   attached, or an admitted recording still renewing it.
2. Native hosts connect to the browser service; they never start or retire one.
3. A muted microphone never ends an admitted recording that still receives
   the call's remote audio.
5. A status reply never waits for a capture's checkpoint.
"""

import io
import threading
import time

import pytest
from test_browser_capture import Tap
from test_verified_admission import broker, report  # noqa: F401

from cassini_talk.browser_service import BrowserConnection, BrowserService
from cassini_talk.call_admission import CAPABILITIES as VERIFIED

BASIC = ["call-signals-v1"]
HELLO = sorted(VERIFIED | {"independent-sessions-v1", "call-evidence-v1", "page-state-v1"})


def hello(service, peer, capabilities):
    service.update(peer, dict(type="hello", version=1, capabilities=capabilities))
    service.update(peer, dict(type="status", recording=False))


@pytest.fixture
def gated(tmp_path, monkeypatch):
    service = BrowserService(tmp_path / "settings.json", notifier=lambda *_: None, require_application=True)
    peer = BrowserConnection(io.BytesIO(), browser_instance="private-browser")
    service.browsers[peer.id] = peer
    sent = []
    monkeypatch.setattr(peer, "send", sent.append)
    monkeypatch.setattr(service.workers, "submit", lambda *_a, **_k: None)

    def configures():
        found = [p["capabilities"] for p in sent if p.get("type") == "configure"]
        sent.clear()
        return found

    def acknowledge(capabilities):
        service.update(peer, dict(type="configured", capabilities=capabilities))

    yield service, peer, configures, acknowledge
    service.closed.set()
    service.workers.shutdown(wait=True)


@pytest.mark.signal_gating
def test_no_strict_proof_while_automatic_recording_is_off(gated):
    service, peer, configures, acknowledge = gated
    service.applications["app"] = True
    hello(service, peer, HELLO)
    assert configures() == [BASIC]
    acknowledge(BASIC)
    service.policy()
    assert configures() == [], "No strict proof, and so no 2 Hz page probe, while automatic recording is off"
    assert not peer.verified_configured
    # The companion can still prove calls: its health is not "unverified".
    assert service.snapshot()["browserPeers"][0]["automaticVerified"] is True


@pytest.mark.signal_gating
def test_strict_proof_follows_automatic_recording_and_an_attached_app(gated, tmp_path):
    service, peer, configures, acknowledge = gated
    service.configure(True)
    hello(service, peer, HELLO)
    assert configures() == [BASIC], "Automatic recording without an attached app admits nothing"
    acknowledge(BASIC)

    service.applications["app"] = True
    service.policy()
    assert configures() == [sorted(VERIFIED)]
    service.policy()
    assert configures() == [], "One configure at a time: the acknowledgement carries no sequence"
    acknowledge(sorted(VERIFIED))
    assert peer.verified_configured and service.snapshot()["browserPeers"][0]["automaticVerified"] is True

    service.applications["app"] = False  # The app paused or closed its lease.
    service.policy()
    assert configures() == [BASIC]
    acknowledge(BASIC)
    assert not peer.verified_configured and peer.signals_configured

    service.applications["app"] = True
    service.policy()
    assert configures() == [sorted(VERIFIED)]
    acknowledge(sorted(VERIFIED))
    service.configure(False)
    assert configures() == [BASIC]


@pytest.mark.signal_gating
def test_an_admitted_recording_keeps_strict_proof_after_automatic_recording_is_off(gated):
    from types import SimpleNamespace

    service, peer, configures, acknowledge = gated
    service.configure(True)
    service.applications["app"] = True
    hello(service, peer, HELLO)
    assert configures() == [sorted(VERIFIED)]
    acknowledge(sorted(VERIFIED))
    capture = SimpleNamespace(
        finished=False, signal_owned=True, directory=None
    )  # Policy leaves a signal-owned stand-in alone.
    service.captures["admitted"] = capture
    service._verified_owners["admitted"] = object()
    service.configure(False)
    assert configures() == [], "Its proof renewals decide when the admitted recording ends"
    capture.finished = True
    service.policy()
    assert configures() == [BASIC]


@pytest.mark.signal_gating
def test_a_companion_without_strict_proof_is_reported_unverified(gated):
    service, peer, configures, acknowledge = gated
    hello(service, peer, sorted(set(HELLO) - VERIFIED | {"call-signals-v1"}))
    assert configures() == [BASIC]
    acknowledge(BASIC)
    assert service.snapshot()["browserPeers"][0]["automaticVerified"] is False


# Item 3: mute.


def admit(service, binding, receiving):
    """An admitted automatic recording of `binding`, inserted after the reports
    so the broker's policy never walks this stand-in capture."""
    from types import SimpleNamespace

    from cassini_talk.browser_capture import Readiness

    def readiness(**_kwargs):
        now = time.monotonic()
        return Readiness(now, [(now, now, True)] if receiving[0] else [], lost=False, others=True)

    key = "admitted-owner"
    service.captures[key] = SimpleNamespace(
        finished=False, starting=False, ready=threading.Event(), readiness=readiness
    )
    service._verified_owners[key] = binding
    return key


def test_muting_yourself_never_ends_a_recording_that_still_hears_the_call(broker):  # noqa: F811
    service, peer, clock, _queued, _sent, _meeting = broker
    report(service, peer)
    binding = service.signal_calls.proof(peer, 2, 0).binding
    report(service, peer, sequence=1, state="unknown")  # Microphone muted: no verdict.
    receiving = [True]
    key = admit(service, binding, receiving)
    for clock[0] in (60.0, 121.0, 600.0, 700.0):
        assert service._verified_owner_action(key) is None
    receiving[0] = False  # The others left: no remote audio arrives.
    clock[0] = 819.0
    assert service._verified_owner_action(key) is None
    clock[0] = 820.0
    assert service._verified_owner_action(key) == "stop:pageGone"


def test_muted_without_remote_audio_still_ends_after_the_proof_deadline(broker):  # noqa: F811
    service, peer, clock, _queued, _sent, _meeting = broker
    report(service, peer)
    binding = service.signal_calls.proof(peer, 2, 0).binding
    report(service, peer, sequence=1, state="unknown")
    key = admit(service, binding, [False])
    clock[0] = 60.0
    assert service._verified_owner_action(key) is None
    clock[0] = 120.0
    assert service._verified_owner_action(key) == "stop:pageGone"


def test_a_navigated_tab_ends_the_recording_even_with_remote_audio(broker):  # noqa: F811
    import copy

    from test_verified_admission import POSITIVE

    service, peer, clock, _queued, _sent, _meeting = broker
    report(service, peer)
    binding = service.signal_calls.proof(peer, 2, 0).binding
    packet = copy.deepcopy(POSITIVE["signal"])
    packet["sequence"] = 1
    row = packet["tabs"][0]
    row["documentGeneration"] = "another-document"
    row["callEvidence"].update(state="unknown", reason="unverified", callGeneration=None)
    service.update(peer, packet)
    key = admit(service, binding, [True])
    clock[0] = 120.0
    assert service._verified_owner_action(key) == "stop:pageGone"


# Item 2: native hosts connect only.


def test_the_control_host_never_starts_a_browser_service(tmp_path, monkeypatch):
    from cassini_talk import broker_lifecycle, browser_control_host, browser_service

    monkeypatch.delenv("CASSINI_CONTROL_SOCKET", raising=False)
    monkeypatch.setattr(browser_control_host, "service_path", lambda: tmp_path / "absent/browser.sock")
    monkeypatch.setattr(browser_service, "ensure_service", lambda *_a, **_k: pytest.fail("started a broker"))
    monkeypatch.setattr(broker_lifecycle, "incumbent", lambda *_a, **_k: pytest.fail("retired a broker"))
    output = io.BytesIO()
    assert browser_control_host.main(input_stream=io.BytesIO(), output_stream=output) == 0
    assert output.getvalue() == b""
    assert not (tmp_path / "absent").exists()


def test_the_control_host_relays_to_a_running_service_of_any_build(tmp_path, monkeypatch):
    import socket

    from cassini_talk import broker_lifecycle, browser_control_host, browser_service
    from cassini_talk.recording_session import read_message

    monkeypatch.delenv("CASSINI_CONTROL_SOCKET", raising=False)
    path = tmp_path / "b.sock"
    monkeypatch.setattr(browser_control_host, "service_path", lambda: path)
    monkeypatch.setattr(browser_service, "ensure_service", lambda *_a, **_k: pytest.fail("started a broker"))
    monkeypatch.setattr(broker_lifecycle, "incumbent", lambda *_a, **_k: pytest.fail("retired a broker"))
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen(1)

        def broker_side():
            connection, _ = listener.accept()
            with connection, connection.makefile("rwb") as stream:
                assert browser_service.read_packet(stream)["role"] == "extension"
                browser_service.send_packet(stream, dict(type="configure", capabilities=BASIC))

        thread = threading.Thread(target=broker_side, daemon=True)
        thread.start()
        output = io.BytesIO()
        reader, writer = socket.socketpair()
        with reader, writer:
            incoming = reader.makefile("rb", buffering=0)
            done = threading.Event()
            result = []
            runner = threading.Thread(
                target=lambda: (
                    result.append(browser_control_host.main(input_stream=incoming, output_stream=output)),
                    done.set(),
                ),
                daemon=True,
            )
            runner.start()
            thread.join(5)
            assert done.wait(5)
        assert result == [0]
    output.seek(0)
    assert read_message(output) == dict(type="configure", capabilities=BASIC)


def test_an_independent_start_without_a_service_never_spawns_one(tmp_path, monkeypatch):
    from test_browser_host import invoke

    from cassini_talk import browser_service

    monkeypatch.setattr(browser_service, "service_path", lambda: tmp_path / "no-broker/browser.sock")
    monkeypatch.setattr(browser_service, "ensure_service", lambda *_a, **_k: pytest.fail("spawned a broker"))
    start = dict(type="start", version=1, independent=True, captureId="app-start", timelineOriginMs=1000)
    code, replies = invoke(tmp_path, [start], launcher=lambda *a, **k: pytest.fail("unexpected launch"))
    assert code == 1 and replies[-1]["type"] == "error"
    assert not (tmp_path / "no-broker").exists()


# Item 5: status never waits on a checkpoint.


def test_status_answers_while_a_checkpoint_holds_the_capture_lock(tmp_path):
    from cassini_talk.browser_capture import BrowserCapture

    capture = BrowserCapture(lambda *_: None, parent=tmp_path, tap_factory=Tap)
    capture.start(dict(type="start", captureId="busy", timelineOriginMs=int(time.time() * 1000), microphone=True))
    try:
        before = capture.snapshot()
        held, release = threading.Event(), threading.Event()

        def checkpoint():
            with capture.lock:  # As RecordingSession's 1 Hz fsync does, under handle().
                held.set()
                release.wait(30)

        thread = threading.Thread(target=checkpoint, daemon=True)
        thread.start()
        assert held.wait(5)
        answered = []
        reader = threading.Thread(target=lambda: answered.append(capture.snapshot()), daemon=True)
        reader.start()
        # Event-gated, not timed (D88): the checkpoint holds the lock until
        # the reply arrives, so a reply that waits for it never arrives.
        reader.join(30)
        try:
            assert not reader.is_alive() and answered == [before], "A status reply waited behind the checkpoint"
            answered[0]["levels"].append(1.0)
            assert capture.snapshot()["levels"] == before["levels"], "Each reply is its own copy"
        finally:
            release.set()
            thread.join(5)
        assert capture.snapshot()["captureId"] == "busy"
    finally:
        capture.stop()


def test_a_status_timeout_keeps_the_application_lease(monkeypatch):
    gi = pytest.importorskip("gi")
    gi.require_version("GLib", "2.0")
    from concurrent.futures import Future

    from cassini_talk import browser_watch

    watch = browser_watch.BrowserWatch.__new__(browser_watch.BrowserWatch)
    watch.closed, watch.lock = threading.Event(), threading.Lock()
    watch._profiles = watch._delivered_profiles = None
    watch.future = None
    watch.absent = None
    unanswered = []
    watch.unanswered = unanswered.append

    class Lease:
        closed = False

        def close(self):
            self.closed = True

    lease = watch.lease = Lease()
    future = Future()
    future.set_result((1.0, None, TimeoutError("timed out")))
    watch._received(future)
    assert unanswered == [1.0] and watch.lease is lease and not lease.closed
    future = Future()
    future.set_result((2.0, None, ConnectionResetError("broker hung up")))
    watch._received(future)
    assert unanswered == [1.0, 2.0] and watch.lease is None and lease.closed
