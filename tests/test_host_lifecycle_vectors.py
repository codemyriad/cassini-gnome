# SPDX-License-Identifier: GPL-3.0-or-later
"""cassini-browser-protocol host lifecycle vectors on GNOME's real client entry points (D-1406).

Convergence, incumbent-wins and protocol-mismatch cases from
browser-protocol/conformance/control/host-lifecycle-vectors.json, against a
real broker process on a private socket. Two installations differ in the
payload identity their clients load; no client may use it to end a broker.
The service-start budget cases belong to D-1401 (run-service-budget.py).
"""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from test_broker_identity import BOUND, close_broker, private  # noqa: F401
from test_installed_build import application, controller

from cassini_talk import (
    broker_identity,
    broker_lifecycle,
    broker_logging,
    browser_control_host,
    browser_host,
    browser_service,
    browser_wire,
)

ROOT = Path(__file__).resolve().parents[1]
VECTORS = json.loads((ROOT / "browser-protocol/conformance/control/host-lifecycle-vectors.json").read_text())


@pytest.fixture
def observed(private, monkeypatch):  # noqa: F811
    """Counts admitted service starts and every client termination attempt."""
    seen = dict(starts=0, terminations=[])
    launch, request = broker_logging.launch, browser_service.request

    def counted_launch(*args, **kwargs):
        seen["starts"] += 1
        return launch(*args, **kwargs)

    def counted_request(action="status", **values):
        if action == "shutdown":
            seen["terminations"].append(("shutdown", values))
        return request(action, **values)

    def attempt(name):
        return lambda *args, **_kwargs: seen["terminations"].append((name, args))

    monkeypatch.setattr(broker_logging, "launch", counted_launch)
    # The lifecycle client asks through browser_wire; the app through browser_service.
    monkeypatch.setattr(browser_service, "request", counted_request)
    monkeypatch.setattr(browser_wire, "request", counted_request)
    for module, name in ((os, "kill"), (os, "killpg"), (signal, "pidfd_send_signal")):
        monkeypatch.setattr(module, name, attempt(name))
    seen["path"] = private
    try:
        yield seen
    finally:
        monkeypatch.undo()  # The test, not a client, ends its broker.
        close_broker(private)


def installation(monkeypatch, name):
    """The payload identity a client of this installation loads."""
    base = dict(broker_identity.expected())
    loaded = dict(base, version=name, buildId=(name.encode().hex() * 64)[:64], moduleRoot=f"/{name}/share")
    monkeypatch.setattr(broker_identity, "expected", lambda *_a, **_k: dict(loaded))


def application_lease(path):
    """BrowserWatch's attach handshake: ready, and a compatible protocol."""
    with browser_service.connect(path, timeout=BOUND) as lease, lease.makefile("rwb") as stream:
        browser_service.send_packet(stream, dict(role="application", active=False, generation=1))
        ready = browser_service.read_packet(stream)
        assert ready["ready"] is True
        broker_lifecycle.check(ready["protocol"])


def thin_host(host, path):
    """A thin native host's whole life: connect, send its role, relay until Chrome closes (D-1441)."""
    chrome_out, host_in = os.pipe()
    host_out, chrome_in = os.pipe()
    os.close(host_in)  # Chrome closed its port at once: the relay ends.
    try:
        assert host(path=path, stdin=chrome_out, stdout=chrome_in) == 0
    finally:
        for descriptor in (chrome_out, host_out, chrome_in):
            os.close(descriptor)


def client(kind, path):
    """One connectAndReadStatus through the entry point each client type uses."""
    if kind == "appWatcher":
        target = browser_service.ensure_service(path)
        application_lease(target)
        return browser_service.request(path=target)
    if kind in ("settings", "setup"):
        return browser_service.request(path=browser_service.ensure_service(path))
    if kind == "controlHost":
        # Native hosts only connect (D-1440): never start, never retire.
        thin_host(browser_control_host.main, path)
        return browser_service.request(path=path)
    if kind == "audioHost":
        thin_host(lambda **kw: browser_host.relay({"role": "audio"}, **kw), path)
        return browser_service.request(path=path)
    if kind == "audioProxy":
        # calls-v2 has no app-side audio proxy: the thin audio host on its
        # default endpoint is the only other audio client.
        thin_host(lambda **kw: browser_host.relay({"role": "audio"}, **dict(kw, path=None)), path)
        return browser_service.request(path=path)
    if kind == "appUpdater":
        # BuildRefresh with a pending update: reads broker activity, closes nothing.
        app, held, finished, _ = application()
        app.browser_watch = object()
        refresh, clock = controller(app, type("Installed", (), dict(changed=lambda self: True, restart=None))())
        refresh.check()
        clock.finish()
        assert finished == [True] and not held
        return browser_service.request(path=path)
    raise AssertionError(kind)


def instance(status):
    identity = status["identity"]
    return identity["pid"], identity["startedAt"]


def test_vectors_cover_the_cases_this_suite_drives():
    assert {"convergence", "incumbentWins", "protocolMismatch"} <= set(VECTORS)
    assert VECTORS["convergence"]["operation"] == "connectAndReadStatus"


def test_convergence_two_installations_and_every_client_type(observed, monkeypatch):
    case = VECTORS["convergence"]
    expect = case["expect"]
    path = observed["path"]
    # The thin audio host (audioProxy) and BuildRefresh use the default endpoint.
    monkeypatch.setattr(browser_service, "service_path", lambda: path)
    monkeypatch.setattr(browser_wire, "service_path", lambda: path)
    monkeypatch.setattr(browser_host, "service_path", lambda: path)
    instances = set()
    rounds = range(case["firstRoundMs"], case["lastRoundMs"] + 1, case["roundIntervalMs"])
    for _at in rounds:
        for kind in case["clients"]:
            for name in case["installations"]:
                with monkeypatch.context() as scoped:
                    installation(scoped, name)
                    status = client(kind, path)
                assert status["protocol"] == broker_lifecycle.PROTOCOL, expect["status"]
                instances.add(instance(status))
    assert len(rounds) == 61
    assert expect["minStarts"] <= observed["starts"] <= expect["maxStarts"]
    assert expect["sameInstance"] and len(instances) == 1
    assert len(observed["terminations"]) == expect["clientTerminationAttempts"] == 0


def test_incumbent_wins_a_second_start_while_listening(observed, monkeypatch):
    case = VECTORS["incumbentWins"]
    path = observed["path"]
    with monkeypatch.context() as scoped:
        installation(scoped, case["start"])
        first = instance(browser_service.request(path=browser_service.ensure_service(path)))
    # The other installation's service starts anyway (e.g. launched directly):
    # it loses the election and exits without touching the endpoint.
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    candidate = subprocess.run(
        [sys.executable, "-m", "cassini_talk.browser_service", "--serve", str(path)],
        env=env,
        capture_output=True,
        timeout=BOUND,
    )
    assert candidate.returncode == 0, candidate.stderr
    assert "exited" in case["expect"]["candidateOutcomes"]
    assert instance(browser_service.request(path=path)) == first
    assert observed["starts"] == case["expect"]["starts"] == 1
    assert len(observed["terminations"]) == case["expect"]["clientTerminationAttempts"] == 0


def test_protocol_mismatch_reports_incompatible_and_keeps_the_service(observed, monkeypatch):
    case = VECTORS["protocolMismatch"]
    path = observed["path"]
    assert case["serviceProtocol"] == broker_lifecycle.PROTOCOL
    with monkeypatch.context() as scoped:
        installation(scoped, case["start"])
        first = browser_service.request(path=browser_service.ensure_service(path))
    assert first["protocol"] == case["serviceProtocol"]
    for protocol in case["clientProtocols"]:
        with monkeypatch.context() as scoped:
            installation(scoped, case["connectFrom"])
            scoped.setattr(broker_lifecycle, "PROTOCOL", protocol)
            with pytest.raises(broker_lifecycle.BrokerIncompatible) as raised:
                browser_service.ensure_service(path)
            assert raised.value.protocol == case["serviceProtocol"], case["expect"]["status"]
            with pytest.raises(broker_lifecycle.BrokerIncompatible):
                application_lease(path)  # BrowserWatch's own check
        assert instance(browser_service.request(path=path)) == instance(first)
    assert observed["starts"] == case["expect"]["starts"] == 1
    assert len(observed["terminations"]) == case["expect"]["clientTerminationAttempts"] == 0
