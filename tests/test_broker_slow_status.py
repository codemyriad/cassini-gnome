# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1281: a live broker slow to answer its status is kept, never waited out as closing."""

import fcntl
import logging
import signal
import socket
import threading

import pytest

from cassini_talk import broker_lifecycle, broker_logging, browser_service, browser_wire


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
    monkeypatch.setattr(browser_wire, "request", no_signal)
    assert broker_lifecycle.incumbent(object(), tmp_path / "b.sock") == {}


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
        real_connect = browser_wire.connect
        # The status read times out like the 0.5 s production bound, sooner.
        monkeypatch.setattr(browser_wire, "connect", lambda target, **_: real_connect(target, timeout=0.05))
        monkeypatch.setattr(browser_wire, "request", no_signal)
        monkeypatch.setattr(broker_logging, "launch", lambda *_, **__: pytest.fail("No replacement broker"))
        try:
            assert browser_service.ensure_service(path) == path
        finally:
            release.set()
            thread.join(30)
    assert len(accepted) == 1


def test_a_link_that_timed_out_is_a_warning_and_reconnects(monkeypatch, caplog):
    from test_broker_stale import run_watch

    timeout = TimeoutError("The older browser service has not finished closing")
    with caplog.at_level(logging.WARNING, logger="cassini_talk.browser_watch"):
        browser_watch, instance = run_watch(monkeypatch, [timeout, None])
    assert instance.calls == ["absent", "followed", "absent"], "Retried, not a crash"
    [record] = [r for r in caplog.records if r.name == browser_watch.LOG.name]
    assert record.levelno == logging.WARNING and record.exc_info is None
    assert "not finished closing" in record.getMessage()
