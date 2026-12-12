# SPDX-License-Identifier: GPL-3.0-or-later
"""Private processes/sockets: the listening broker wins, updates itself and exits gracefully (D-1406)."""

import base64
import contextlib
import fcntl
import json
import os
import queue
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from cassini_talk import browser_service
from cassini_talk.broker_lifecycle import PROTOCOL, BrokerIncompatible

ROOT = Path(__file__).resolve().parents[1]
BOUND = 8


@pytest.fixture
def private(tmp_path, monkeypatch):
    for key, value in dict(
        HOME=tmp_path / "home",
        XDG_CONFIG_HOME=tmp_path / "config",
        XDG_DATA_HOME=tmp_path / "data",
        XDG_STATE_HOME=tmp_path / "state",
        XDG_RUNTIME_DIR=tmp_path / "run",
        CASSINI_LIBRARY_DIR=tmp_path / "Library",
    ).items():
        monkeypatch.setenv(key, str(value))
    from cassini_talk import broker_logging

    monkeypatch.setattr(broker_logging, "journal_stream", lambda: None)
    return tmp_path / "b.sock"


def readable(stream):
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        assert selector.select(BOUND), "Broker process did not become ready"


@contextlib.contextmanager
def legacy(path, module="cassini_viewer", *, active=False):
    package = path.parent / module
    package.mkdir()
    (package / "__init__.py").touch()
    shutil.copyfile(ROOT / "tests/fixtures/legacy_browser_service.py", package / "browser_service.py")
    if active:
        path.with_suffix(".busy").touch()
    process = subprocess.Popen(
        [sys.executable, "-m", module + ".browser_service", "--serve", str(path)],
        env=dict(os.environ, PYTHONPATH=str(path.parent), CASSINI_LEGACY_TEST="1"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        readable(process.stdout)
        assert process.stdout.readline().strip() == "READY"
        yield process
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
        process.communicate(timeout=BOUND)


def close_broker(path):
    """Ends a test broker the way only its owner may: SIGTERM, its normal exit (D-1406)."""
    try:
        status = browser_service.request(path=path)
    except browser_service.BROKER_ABSENT:
        return
    if isinstance(status.get("identity"), dict):
        descriptor = os.pidfd_open(status["identity"]["pid"])
        try:
            signal.pidfd_send_signal(descriptor, signal.SIGTERM)
            readable(descriptor)
        finally:
            os.close(descriptor)
        with contextlib.suppress(ChildProcessError):
            os.waitpid(status["identity"]["pid"], os.WNOHANG)


def stop_broker(service, thread):
    service.close()
    thread.join(BOUND)
    assert not thread.is_alive(), "The test broker did not exit"


def test_running_broker_is_reused_and_the_app_link_reports_its_protocol(private):
    try:
        browser_service.ensure_service(private)
        first = browser_service.request(path=private)
        assert first["protocol"] == PROTOCOL == 3 and first["identity"]["moduleRoot"]
        assert first["identity"]["pid"] != os.getpid()
        assert first["identity"]["startedAt"] <= time.time_ns() // 1_000_000
        browser_service.ensure_service(private)
        assert browser_service.request(path=private)["identity"] == first["identity"]
        with browser_service.connect(private) as link, link.makefile("rwb") as stream:
            browser_service.send_packet(stream, dict(role="application", active=False, generation=1))
            assert browser_service.read_packet(stream) == dict(ready=True, protocol=PROTOCOL)
    finally:
        close_broker(private)


@pytest.mark.parametrize("module,active", [("cassini_viewer", False), ("cassini_viewer", True), ("unrelated", False)])
def test_a_broker_without_protocol_or_shutdown_request_is_kept_and_reported_incompatible(private, module, active):
    """Before 2026-11-06 a broker had no protocol and no shutdown request: never signalled now."""
    monkey = pytest.MonkeyPatch()
    monkey.setattr(signal, "pidfd_send_signal", lambda *_: pytest.fail("A client signalled a broker"))
    try:
        with legacy(private, module, active=active) as old:
            with pytest.raises(BrokerIncompatible) as raised:
                browser_service.ensure_service(private)
            assert raised.value.protocol is None
            assert old.poll() is None
            status = browser_service.request(path=private)
            assert "identity" not in status and status["statuses"][0]["recording"] is active
    finally:
        monkey.undo()


@contextlib.contextmanager
def protocol2(path, *, busy=False, linger=None):
    """A protocol 2 broker (2026-11-06 to D-1406): it closes when an idle shutdown asks."""
    identity = dict(app="cassini-talk", version="older", buildId="0" * 64, moduleRoot="/older", pid=1, startedAt=1)
    asked, closed, ready = [], threading.Event(), threading.Event()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    def serve():
        with path.with_suffix(".lock").open("w") as lock, socket.socket(socket.AF_UNIX) as server:
            fcntl.flock(lock, fcntl.LOCK_EX)
            server.bind(str(path))
            server.listen()
            server.settimeout(0.05)
            ready.set()
            while not closed.is_set():
                try:
                    connection, _ = server.accept()
                except TimeoutError:
                    continue
                with connection, connection.makefile("rwb") as stream:
                    packet = browser_service.read_packet(stream)
                    if packet is None:
                        continue
                    if packet.get("action") == "shutdown":
                        asked.append(packet)
                        result = dict(shutdown=not busy and packet.get("identity") == identity)
                        if result["shutdown"]:
                            closed.set()
                            path.unlink()
                    else:
                        statuses = [dict(recording=busy)]
                        result = dict(identity=identity, idleShutdown=True, protocol=2, statuses=statuses, meetings=[])
                    browser_service.send_packet(stream, result)
            if not asked:
                path.unlink()  # Closed by the test; a replacement may own the path otherwise.
            if linger is not None:
                linger.set()  # Socket gone, lock still held: it is still closing.
                assert release.wait(BOUND), "release the closing broker's lock"

    release = threading.Event()
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    assert ready.wait(BOUND)
    try:
        yield SimpleNamespace(asked=asked, closed=closed, release=release)
    finally:
        closed.set()
        release.set()
        thread.join(BOUND)


def test_an_idle_protocol_2_broker_is_asked_once_to_close_and_one_replacement_starts(private, monkeypatch):
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda *_: pytest.fail("A client signalled a broker"))
    try:
        with protocol2(private) as old:
            assert browser_service.ensure_service(private) == private
            assert old.closed.is_set() and len(old.asked) == 1
        current = browser_service.request(path=private)
        assert current["protocol"] == PROTOCOL
        # It only goes up: the replacement is never asked to close.
        browser_service.ensure_service(private)
        assert browser_service.request(path=private)["identity"] == current["identity"]
    finally:
        monkeypatch.undo()  # The test itself ends its broker with SIGTERM.
        close_broker(private)


def test_a_recording_protocol_2_broker_is_kept_and_reported_incompatible(private):
    with protocol2(private, busy=True) as old:
        with pytest.raises(BrokerIncompatible) as raised:
            browser_service.ensure_service(private)
        assert raised.value.protocol == 2 and not old.asked and not old.closed.is_set()


@pytest.mark.parametrize("protocol", [3, 4])
def test_a_protocol_3_broker_of_another_build_is_kept_and_refuses_shutdown(private, monkeypatch, protocol):
    """D-1406 rules 2 and 3: neither another build nor another protocol lets a client end it."""
    service = browser_service.BrowserService(private.with_suffix(".json"))
    service.identity.update(version="other", buildId="f" * 64, moduleRoot="/another/installation")
    path, ready = private, threading.Event()
    if protocol != PROTOCOL:
        monkeypatch.setattr(browser_service, "PROTOCOL", protocol)
    thread = threading.Thread(target=service.serve, args=(path, ready), daemon=True)
    thread.start()
    assert ready.wait(BOUND)
    from cassini_talk import broker_logging

    monkeypatch.setattr(broker_logging, "launch", lambda *_a, **_k: pytest.fail("Started a second broker"))
    try:
        if protocol == PROTOCOL:
            assert browser_service.ensure_service(path) == path
        else:
            with pytest.raises(BrokerIncompatible):
                browser_service.ensure_service(path)
        refused = browser_service.request("shutdown", path=path, identity=dict(service.identity))
        assert refused == dict(shutdown=False, reason="selfManaged")
        assert thread.is_alive() and not service.closed.is_set()
        assert browser_service.request(path=path)["identity"]["buildId"] == "f" * 64
    finally:
        stop_broker(service, thread)


def test_sigterm_finalizes_capture_and_removes_the_socket(private):
    from browser_fixture import Audio, Companion, start_packet

    companion = audio = None
    try:
        browser_service.ensure_service(private)
        identity = browser_service.request(path=private)["identity"]
        companion = Companion(private, answer=False)
        companion.meeting(2, title="Synthetic manual writer")
        meeting = f"{browser_service.request(path=private)['meetings'][0]['id']}"
        with ThreadPoolExecutor(1) as executor:
            asking = executor.submit(browser_service.request, "start", path=private, id=meeting)
            deadline = time.monotonic() + BOUND
            while not companion.commands and time.monotonic() < deadline:
                time.sleep(0.01)
            command = companion.commands[0]
            assert command["action"] == "start"
            audio = Audio(private, start_packet("generated", request_id=command["requestId"], microphone=False))
            companion.send(dict(type="result", requestId=command["requestId"], ok=True))
            assert "error" not in asking.result(BOUND)
        directory = Path(audio.started["path"])
        audio.send(dict(type="track", id="wire", kind="remote", label="Generated", sampleRate=48000, channels=1))
        audio.send(dict(type="audio", id="wire", sequence=0, offsetMs=0, pcm=base64.b64encode(bytes(960)).decode()))
        descriptor = os.pidfd_open(identity["pid"])
        try:
            signal.pidfd_send_signal(descriptor, signal.SIGTERM)
            readable(descriptor)
        finally:
            os.close(descriptor)
        with contextlib.suppress(ChildProcessError):
            os.waitpid(identity["pid"], 0)
        assert not private.exists()
        saved = json.loads((directory / "session.json").read_text())
        assert saved["problem"] == "Recording service closed" and saved["tracks"][0]["frames"] == 480
    finally:
        for link in (audio, companion):
            if link is not None:
                link.close()
        close_broker(private)


@pytest.mark.parametrize("protocol", [None, 2, 3, 4])
def test_the_app_link_uses_any_compatible_broker_and_refuses_another_protocol(private, protocol):
    """The app's one link (BrowserWatch) checks one integer protocol, never the build (D-1406)."""
    pytest.importorskip("gi")
    from cassini_talk.browser_watch import BrowserWatch

    ready = threading.Event()
    errors = []
    identity = dict(app="cassini-talk", version="older", buildId="older", moduleRoot="/older")

    def serve():
        try:
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(private))
                server.listen()
                ready.set()
                connection, _ = server.accept()
                with connection, connection.makefile("rwb") as stream:
                    assert browser_service.read_packet(stream)["role"] == "application"
                    packet = dict(ready=True, identity=identity)
                    if protocol is not None:
                        packet["protocol"] = protocol
                    browser_service.send_packet(stream, packet)
                    if protocol == PROTOCOL:
                        return  # A compatible link: it ends when the service leaves.
                    assert stream.read() == b"", "An incompatible service is left alone"
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    assert ready.wait(BOUND)
    watch = object.__new__(BrowserWatch)
    watch.path, watch.closed, watch.lock = private, threading.Event(), threading.Lock()
    watch.connection, watch.active, watch.generation = None, True, 1
    try:
        if protocol == PROTOCOL:
            watch._follow()  # Accepted; returns once the service closes the link.
        else:
            with pytest.raises(BrokerIncompatible) as raised:
                watch._follow()
            assert raised.value.protocol == protocol
    finally:
        thread.join(BOUND)
    assert not thread.is_alive() and not errors, errors


def test_installed_identity_reads_the_generated_manifest_and_source_patch_changes_identity(tmp_path):
    from test_installed_build import payload

    from cassini_talk.broker_identity import expected

    value, root, _launcher = payload(tmp_path)
    assert expected(root)["buildId"] == value["buildId"] and expected(root)["version"] == value["version"]
    (root / "build-info.json").unlink()
    before = expected(root)
    (root / "cassini_talk/example.py").write_text("different source")
    assert expected(root)["buildId"] != before["buildId"]


def test_installation_changed_reads_its_own_manifest_and_waits_for_a_complete_install(tmp_path):
    from test_installed_build import payload

    from cassini_talk.broker_identity import expected, installation_changed

    _value, root, _launcher = payload(tmp_path / "one", text="old")
    loaded = expected(root)
    assert not installation_changed(loaded)
    newer, _root, _launcher = payload(tmp_path / "two", text="new")
    (root / "build-info.json").write_text(json.dumps(newer))
    with pytest.raises(OSError, match="still being installed"):
        installation_changed(loaded)  # Manifest first, files later.
    (root / "cassini_talk/example.py").write_text("new")
    assert installation_changed(loaded)
    (root / "build-info.json").unlink()
    with pytest.raises(OSError, match="still being installed"):
        installation_changed(loaded)  # Not a source checkout: an upgrade in progress.


def test_installation_changed_ignores_other_installations(tmp_path):
    from test_installed_build import payload

    from cassini_talk.broker_identity import expected, installation_changed

    _value, mine, _launcher = payload(tmp_path / "mine", text="mine")
    _value, other, _launcher = payload(tmp_path / "other", text="other")
    loaded = expected(mine)
    (other / "cassini_talk/example.py").write_text("updated elsewhere")
    assert not installation_changed(loaded)


def test_flatpak_installation_changed_asks_the_host_for_its_current_deployment(monkeypatch):
    from cassini_talk import broker_identity, installed_build

    loaded = dict(broker_identity.expected())
    current = dict(version=loaded["version"], buildId=loaded["buildId"])
    monkeypatch.setenv("FLATPAK_ID", "io.codemyriad.CassiniTalk")
    monkeypatch.setattr(installed_build, "host_identity", lambda: (current, Path("/deployment")))
    assert not broker_identity.installation_changed(loaded)
    current["buildId"] = "f" * 64
    assert broker_identity.installation_changed(loaded)


@contextlib.contextmanager
def self_updating(private, monkeypatch, changed):
    """A self-checking broker whose installation checks and shutdown decisions are observable.

    `checks` receives every installation check's answer; `decisions` receives
    the busy answer of every self-update decision serve() takes (under the
    lock, right before it would close). Tests wait on these instead of sleeping.
    """
    from cassini_talk import broker_identity

    checks, decisions = queue.Queue(), queue.Queue()

    def check(loaded):
        result = changed.is_set()
        checks.put(result)
        return result

    monkeypatch.setattr(broker_identity, "installation_changed", check)
    service = browser_service.BrowserService(private.with_suffix(".json"))
    busy = service.busy
    ready = threading.Event()
    thread = threading.Thread(target=service.serve, args=(private, ready), kwargs=dict(self_check=0.01), daemon=True)

    def deciding():
        result = busy()
        if threading.current_thread() is thread:  # serve()'s decision, not a status reply
            decisions.put(result)
        return result

    service.busy = deciding
    thread.start()
    assert ready.wait(BOUND)
    try:
        yield service, thread, checks, decisions
    finally:
        stop_broker(service, thread)


def test_the_broker_exits_once_idle_after_its_own_installation_changed(private, monkeypatch):
    changed = threading.Event()
    with self_updating(private, monkeypatch, changed) as (service, thread, checks, decisions):
        # A second check proves the watcher read the first "unchanged" and kept going.
        assert checks.get(timeout=BOUND) is False and checks.get(timeout=BOUND) is False
        assert thread.is_alive() and decisions.empty(), "An unchanged installation keeps its broker"
        changed.set()
        thread.join(BOUND)
        assert not thread.is_alive() and service.closed.is_set() and not private.exists()
        assert decisions.get_nowait() is False, "It closed through the idle decision"
        # A Start that takes the lock after that decision starts nothing.
        service.registry.start_fallback = lambda *_a, **_k: pytest.fail("Started a recording while closing")
        with pytest.raises(ValueError, match="closing"):
            service._start_browser(("browser", 2), False, None)
        service._start_fallback()
        assert not service.pending_starts and not service._fallback_starts


@pytest.mark.parametrize("activity", ["capture", "group", "pending", "fallback"])
def test_the_self_update_waits_for_inflight_recording_operations(private, monkeypatch, activity):
    from types import SimpleNamespace as Capture

    changed = threading.Event()
    with self_updating(private, monkeypatch, changed) as (service, thread, checks, decisions):
        with service.lock:
            if activity == "capture":
                service.captures["opening"] = Capture(finished=False, directory=None)
            elif activity == "group":
                service.groups["generated"] = dict(cancelled=False)
            elif activity == "pending":
                service.pending_starts[("browser", 2)] = dict(automatic=True, cancelled=False)
            else:
                service._fallback_starts += 1
        changed.set()
        # Barrier: serve() noticed the change and took its shutdown decision
        # while the in-flight state was present, and chose to stay up.
        assert decisions.get(timeout=BOUND) is True, f"{activity} must keep the broker up"
        assert thread.is_alive() and not service.closed.is_set()
        with service.lock:
            service.captures.clear()
            service.groups.clear()
            service.pending_starts.clear()
            service._fallback_starts = 0
        thread.join(BOUND)
        assert not thread.is_alive() and service.closed.is_set()
