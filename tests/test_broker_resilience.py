# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1282: a transient failure in the broker's accept loop never ends a recording.

The broker's serve() loop owns every live capture: when it exits, its cleanup
finishes them all. A single failed policy tick (an unexpected inventory row) or
a failed accept() (a full descriptor table) used to propagate out of that loop,
so an automatic meeting recording stopped mid-call, and the app's next poll saw
"The older browser service has not finished closing" (D-1281) while the dying
broker saved them. Every wait here is on an event, never on wall-clock time.
"""

import errno
import logging
import socket
import threading
from types import SimpleNamespace

import pytest
from broker_fixture import stop_broker

from cassini_talk import browser_service
from cassini_talk.browser_service import BrowserService, request

BOUND = 10  # Liveness bound for a broker thread; no assertion reads time.


class LiveCapture:
    """A recording the broker owns, still running; records every Stop."""

    def __init__(self, directory):
        self.directory = directory
        self.host = SimpleNamespace(session=SimpleNamespace(manifest=dict(tracks=[])))
        self.finished = False
        self.stops = []

    def stop(self, problem=None, **values):
        self.stops.append((problem, values))
        self.finished = True


@pytest.fixture
def broker(tmp_path):
    services = []

    def start(service):
        path = tmp_path / "private/browser.sock"
        ready = threading.Event()
        thread = threading.Thread(target=service.serve, args=(path, ready), daemon=True)
        thread.start()
        assert ready.wait(BOUND)
        services.append((service, thread, path))
        return path, thread

    yield start
    for service, thread, path in services:
        stop_broker(service, thread, path)


def new_service(tmp_path):
    return BrowserService(tmp_path / "settings.json", command_timeout=0.3, capture_parent=tmp_path / "library")


def test_failed_ticks_keep_the_broker_and_its_recording(tmp_path, broker, caplog, monkeypatch):
    service = new_service(tmp_path)
    capture = LiveCapture(tmp_path / "library/meeting")
    survived = threading.Event()
    calls = []

    def tick():
        calls.append(len(calls))
        if len(calls) <= 3:
            raise KeyError("sourceCount")  # e.g. a malformed inventory row
        survived.set()

    monkeypatch.setattr(service, "tick", tick)
    service.captures["capture-1"] = capture
    caplog.set_level(logging.DEBUG, logger="cassini_talk.browser_service")
    path, thread = broker(service)
    assert survived.wait(BOUND)
    assert thread.is_alive()
    assert capture.stops == []
    # The same failure is logged in full once, not on every tick.
    errors = [r for r in caplog.records if r.levelno == logging.ERROR and "tick failed" in r.getMessage()]
    assert len(errors) == 1
    assert "recordings continue" in errors[0].getMessage()
    assert errors[0].exc_info[0] is KeyError


def test_a_failed_accept_does_not_close_the_broker(tmp_path, broker, caplog, monkeypatch):
    real = socket.socket
    failures = []

    class FlakyListener(real):
        def accept(self):
            if not failures:
                failures.append(True)
                raise OSError(errno.EMFILE, "Too many open files")
            return super().accept()

    monkeypatch.setattr(browser_service.socket, "socket", FlakyListener)
    service = new_service(tmp_path)
    caplog.set_level(logging.INFO, logger="cassini_talk.browser_service")
    path, thread = broker(service)
    monkeypatch.setattr(browser_service.socket, "socket", real)
    # The broker accepts and answers the next connection after the failure.
    assert request(path=path)["meetings"] == []
    assert failures == [True]
    assert thread.is_alive()
    assert any("accept failed; recordings continue" in r.getMessage() for r in caplog.records)


def test_the_broker_logs_why_it_closes_and_finishes_its_recordings(tmp_path, broker, caplog, monkeypatch):
    service = new_service(tmp_path)
    capture = LiveCapture(tmp_path / "library/meeting")
    monkeypatch.setattr(service, "tick", lambda: None)
    service.captures["capture-1"] = capture
    caplog.set_level(logging.INFO, logger="cassini_talk.browser_service")
    path, thread = broker(service)
    stop_broker(service, thread, path)
    assert capture.stops == [("Recording service closed", dict(user_stopped=False))]
    messages = [r.getMessage() for r in caplog.records]
    assert "Browser service closing because it was asked to close; finishing 1 recording(s)" in messages


def test_a_broken_listener_still_closes_the_broker(tmp_path, broker, caplog, monkeypatch):
    real = socket.socket

    class DeadListener(real):
        def accept(self):
            raise OSError(errno.EBADF, "Bad file descriptor")

    monkeypatch.setattr(browser_service.socket, "socket", DeadListener)
    service = new_service(tmp_path)
    capture = LiveCapture(tmp_path / "library/meeting")
    service.captures["capture-1"] = capture
    caplog.set_level(logging.INFO, logger="cassini_talk.browser_service")
    path = tmp_path / "private/browser.sock"
    ready = threading.Event()
    failure = []

    def serve():
        try:
            service.serve(path, ready)
        except OSError as error:
            failure.append(error.errno)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    thread.join(BOUND)
    assert not thread.is_alive()
    assert failure == [errno.EBADF]
    assert capture.stops == [("Recording service closed", dict(user_stopped=False))]
    assert any(
        "its listening socket failed" in r.getMessage() and "finishing 1 recording(s)" in r.getMessage()
        for r in caplog.records
    )


def test_every_lifecycle_stop_logs_its_cause(tmp_path, caplog):
    service = new_service(tmp_path)
    capture = LiveCapture(tmp_path / "library/meeting")
    capture.capture_id = "capture-1"
    service._capture_policy_pending.add("capture-1")
    caplog.set_level(logging.INFO, logger="cassini_talk.browser_service")
    service._capture_lifecycle("capture-1", capture, None, "stop:pageGone")
    assert capture.stops == [(None, dict(reason="pageGone", user_stopped=False))]
    assert "capture-1" not in service._capture_policy_pending
    assert any(
        r.getMessage()
        == "Stopping browser recording capture-1: the meeting page did not return within 120 s (call lifecycle)"
        for r in caplog.records
    )
    service.close()
    service.workers.shutdown(wait=False)


def test_a_capture_logs_its_end_reason_once(caplog):
    from cassini_talk.browser_capture import BrowserCapture

    capture = BrowserCapture(lambda *_: None)
    capture.capture_id = "capture-2"
    caplog.set_level(logging.INFO, logger="cassini_talk.browser_capture")
    capture.request_stop(reason="tabClosed")
    capture.request_stop(reason="user", user_stopped=True)  # joins; the first claim stands
    assert [r.getMessage() for r in caplog.records if "stopping" in r.getMessage()] == [
        "Recording capture-2 stopping: reason=tabClosed"
    ]
