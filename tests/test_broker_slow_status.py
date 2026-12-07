# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1281: a live broker slow to answer its status is kept, never waited out as closing."""

import contextlib
import fcntl
import logging
import os
import signal
import socket
import threading
from concurrent.futures import Future

import pytest

from cassini_talk import broker_identity, broker_lifecycle, broker_logging, browser_service


def no_wait(*_, **__):
    pytest.fail("A live broker holds its lock: waiting for its release can only time out")


def no_signal(*_, **__):
    pytest.fail("A broker that did not answer must never be signalled")


@pytest.fixture
def guarded(monkeypatch):
    monkeypatch.setattr(broker_lifecycle, "_released", no_wait)
    monkeypatch.setattr(signal, "pidfd_send_signal", no_signal)


def test_a_status_timeout_keeps_the_broker_instead_of_waiting_for_its_lock(guarded, monkeypatch, tmp_path):
    def inspect(_):
        raise TimeoutError("timed out")

    monkeypatch.setattr(broker_lifecycle, "inspect", inspect)
    monkeypatch.setattr(browser_service, "request", no_signal)
    monkeypatch.setattr(os, "pidfd_open", no_signal)
    assert broker_lifecycle.reusable(object(), tmp_path / "b.sock") is True


@pytest.mark.parametrize("failure", ["recheck-timeout", "recheck-backlog"])
def test_a_legacy_broker_that_stops_answering_on_recheck_is_kept(failure, guarded, monkeypatch, tmp_path):
    status = dict(identity={"buildId": "old"}, statuses=[], meetings=[])
    calls = []

    def inspect(connection):
        calls.append(connection)
        if len(calls) > 1:
            raise TimeoutError("timed out")
        return status, (123, os.getuid(), 0)

    def connect(*_, **__):
        if failure == "recheck-backlog":
            raise BlockingIOError("listener backlog is full")
        return contextlib.nullcontext(object())

    monkeypatch.setattr(broker_lifecycle, "inspect", inspect)
    monkeypatch.setattr(broker_identity, "target", lambda: {"buildId": "new"})
    monkeypatch.setattr(broker_identity, "matches", lambda *_: False)
    monkeypatch.setattr(broker_lifecycle, "_legacy_process", lambda *_: True)
    monkeypatch.setattr(os, "pidfd_open", lambda *_: os.open("/dev/null", os.O_RDONLY))
    monkeypatch.setattr(browser_service, "connect", connect)
    assert broker_lifecycle.reusable(object(), tmp_path / "b.sock") is True
    assert len(calls) == (2 if failure == "recheck-timeout" else 1)


def test_ensure_service_returns_a_listening_broker_that_is_too_busy_to_answer(guarded, monkeypatch, tmp_path):
    """The reported trace: a real listener that accepts but does not answer
    while it holds its lock (a running broker under load). ensure_service
    keeps it and returns at once instead of raising TimeoutError after 5 s."""
    directory = tmp_path / "service"
    directory.mkdir(mode=0o700)
    path = directory / "browser.sock"
    accepted, release = [], threading.Event()
    with (
        open(path.with_suffix(".lock"), "w") as lock,
        socket.socket(socket.AF_UNIX) as server,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        server.bind(str(path))
        server.listen(4)

        def serve():
            connection, _ = server.accept()
            accepted.append(connection)
            release.wait(30)  # Never answers until the test is done.
            connection.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        real_connect = browser_service.connect
        # The status read times out like the 0.5 s production bound, sooner.
        monkeypatch.setattr(browser_service, "connect", lambda target, **_: real_connect(target, timeout=0.05))
        monkeypatch.setattr(broker_identity, "target", lambda: pytest.fail("No identity lookup without a status"))
        monkeypatch.setattr(broker_logging, "launch", lambda *_, **__: pytest.fail("No replacement broker"))
        try:
            assert browser_service.ensure_service(path) == path
        finally:
            release.set()
            thread.join(30)
    assert len(accepted) == 1


def test_a_poll_that_timed_out_is_a_warning_and_an_unanswered_poll(caplog):
    pytest.importorskip("gi")
    from cassini_talk import browser_watch

    watch = object.__new__(browser_watch.BrowserWatch)
    watch.closed, watch.lock, watch.lease, watch.future = threading.Event(), threading.Lock(), None, object()
    watch._profiles = watch._delivered_profiles = None
    unanswered = []
    watch.unanswered, watch.absent = unanswered.append, None
    future = Future()
    future.set_result((7.0, None, TimeoutError("The older browser service has not finished closing")))
    with caplog.at_level(logging.WARNING, logger=browser_watch.LOG.name):
        watch._received(future)
    assert unanswered == [7.0] and watch.future is None
    [record] = [r for r in caplog.records if r.name == browser_watch.LOG.name]
    assert record.levelno == logging.WARNING and record.exc_info is None
    assert "not finished closing" in record.getMessage()
