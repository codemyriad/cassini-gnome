# SPDX-License-Identifier: GPL-3.0-or-later
"""Client lifecycle edges: busy evidence, closing peers and one serialized replacement (D-1406)."""

import contextlib
import os
import signal
import subprocess
import threading
from types import SimpleNamespace

import pytest
from test_broker_identity import BOUND, close_broker, private, protocol2  # noqa: F401
from test_installed_build import application, controller, payload

from cassini_talk import broker_identity, broker_lifecycle, browser_service
from cassini_talk.browser_audio_proxy import BrowserAudioProxy


def test_native_manifest_cannot_publish_a_mixed_payload_identity(tmp_path):
    _, root, _ = payload(tmp_path, text="old")
    newer, _, _ = payload(tmp_path, text="new")
    module = root / "cassini_talk/example.py"
    module.write_text("old")
    with pytest.raises(OSError, match="still being installed"):
        broker_identity.expected(root)
    module.write_text("new")
    assert broker_identity.expected(root)["buildId"] == newer["buildId"]


@pytest.mark.parametrize("flag", ["stopping", "starting"])
def test_a_protocol_2_capture_saving_or_starting_is_busy_without_a_phase(flag, monkeypatch, tmp_path):
    status = dict(protocol=2, idleShutdown=True, statuses=[dict(recording=False, **{flag: True})])
    monkeypatch.setattr(broker_lifecycle, "inspect", lambda _: (status, (123, os.getuid(), 0)))
    monkeypatch.setattr(browser_service, "request", lambda *_a, **_k: pytest.fail("Asked a busy broker to close"))
    assert broker_lifecycle.incumbent(object(), tmp_path / "b.sock") is status


@pytest.mark.parametrize("protocol", [3, 4, 99])
def test_a_self_updating_broker_is_never_asked_to_close_even_idle(protocol, monkeypatch, tmp_path):
    status = dict(protocol=protocol, idleShutdown=True, identity=dict(buildId="other"), statuses=[], meetings=[])
    monkeypatch.setattr(broker_lifecycle, "inspect", lambda _: (status, (123, os.getuid(), 0)))
    monkeypatch.setattr(browser_service, "request", lambda *_a, **_k: pytest.fail("Asked a broker to close"))
    monkeypatch.setattr(broker_lifecycle, "_released", lambda *_a, **_k: pytest.fail("Waited out a live broker"))
    assert broker_lifecycle.incumbent(object(), tmp_path / "b.sock") is status


def test_build_refresh_checks_broker_activity_and_never_closes_it(monkeypatch):
    app, held, finished, _ = application()
    app.browser_watch = object()
    actions = []

    def request(action="status", **_):
        actions.append(action)
        return dict(statuses=[], meetings=[])

    monkeypatch.setattr(browser_service, "request", request)
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda *_: pytest.fail("BuildRefresh signalled the broker"))
    refresh, clock = controller(app, SimpleNamespace(changed=lambda: True, restart=None))
    refresh.check()
    clock.finish()
    assert actions == ["status"] and finished == [True] and not held


@pytest.mark.parametrize("stage", ["inspect", "shutdown"])
def test_peer_exiting_during_the_one_time_retirement_still_waits_for_its_lock(stage, tmp_path, monkeypatch):
    waited = []
    status = dict(identity={}, protocol=2, idleShutdown=True, statuses=[], meetings=[])

    def inspect(_):
        if stage == "inspect":
            raise BrokenPipeError("peer closing")
        return status, (123, os.getuid(), 0)

    def gone(*_, **__):
        raise FileNotFoundError("peer already gone")

    monkeypatch.setattr(broker_lifecycle, "inspect", inspect)
    monkeypatch.setattr(broker_lifecycle, "_released", lambda *_: waited.append(True))
    monkeypatch.setattr(browser_service, "request", gone)
    assert broker_lifecycle.incumbent(object(), tmp_path / "b.sock") is None
    assert waited == [True]


def test_concurrent_ensure_waits_for_the_closing_lock_before_starting_one_replacement(private, monkeypatch):  # noqa: F811
    contended = threading.Event()
    flock = broker_lifecycle.fcntl.flock

    def observe_lock(descriptor, flags):
        try:
            return flock(descriptor, flags)
        except BlockingIOError:
            if threading.current_thread().name == "second-ensure":
                contended.set()
            raise

    monkeypatch.setattr(broker_lifecycle.fcntl, "flock", observe_lock)
    popen, launches = subprocess.Popen, []
    answers, errors = [], []

    def ensure():
        try:
            answers.append(browser_service.ensure_service(private))
        except Exception as error:
            errors.append(error)

    first = threading.Thread(target=ensure, name="first-ensure")
    second = threading.Thread(target=ensure, name="second-ensure")
    linger = threading.Event()
    with protocol2(private, linger=linger) as old:

        def spawn(*args, **kwargs):
            assert old.release.is_set(), "never spawn while the old broker still owns its lock"
            launches.append(True)
            return popen(*args, **kwargs)

        monkeypatch.setattr(subprocess, "Popen", spawn)
        try:
            first.start()
            assert linger.wait(BOUND), "old socket unlinked, old lock still held"
            assert not private.exists()
            second.start()
            assert contended.wait(BOUND), "concurrent client waits inside the same handover"
            assert not answers and not launches
        finally:
            old.release.set()
            first.join(BOUND)
            if second.ident is not None:
                second.join(BOUND)
    try:
        assert not first.is_alive() and not second.is_alive()
        assert not errors and answers == [private, private] and launches == [True]
        assert len(old.asked) == 1
        with (
            contextlib.closing(BrowserAudioProxy(path=private)) as one,
            contextlib.closing(BrowserAudioProxy(path=private)) as two,
        ):
            assert one.identity == two.identity
            assert one.identity["pid"] != os.getpid()
    finally:
        close_broker(private)
