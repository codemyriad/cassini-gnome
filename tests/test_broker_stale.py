# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1406: an incompatible browser service is a status (brokerStale), logged once, never replaced."""

import logging
import threading
from concurrent.futures import Future

import pytest

from cassini_talk.broker_lifecycle import BrokerIncompatible
from cassini_talk.browser_connection import BrowserConnection, state_text
from cassini_talk.strings import text


def controller(changes):
    return BrowserConnection(
        lambda: changes.append(True), available=False, later=lambda *_: 0, post=lambda *_: 0, cancel=lambda *_: None
    )


def test_an_incompatible_service_is_broker_stale_until_a_compatible_one_answers():
    changes = []
    connection = controller(changes)
    connection.observe(dict(connectedBrowsers=1, browserNames=["Generated"]))
    assert connection.snapshot()["phase"] == "connected"
    connection.mark_broker_stale()
    connection.mark_broker_stale()
    state = connection.snapshot()
    assert state["phase"] == "brokerStale" and len(changes) == 2, "Marked once, not every poll"
    reason = text("browser.state.reason.temporary")
    assert state_text(state) == text("browser.state.failed", reason=reason)
    connection.observe(dict(connectedBrowsers=1, browserNames=["Generated"]))
    assert connection.snapshot()["phase"] == "connected" and len(changes) == 3


def test_a_setup_failure_keeps_its_retry_over_broker_stale():
    from cassini_talk.companion import SetupError

    connection = controller([])
    connection.mark_broker_stale()
    connection.error = SetupError("buildMissing", retryable=True)
    assert connection.snapshot()["phase"] == "failed"


def watch():
    pytest.importorskip("gi")
    from cassini_talk import browser_watch

    instance = object.__new__(browser_watch.BrowserWatch)
    instance.closed, instance.lock, instance.lease, instance.future = threading.Event(), threading.Lock(), None, None
    instance._profiles = instance._delivered_profiles = None
    instance.calls = []
    instance.unanswered = lambda at: instance.calls.append(("unanswered", at))
    instance.absent = lambda at: instance.calls.append(("absent", at))
    instance.incompatible = lambda at: instance.calls.append(("incompatible", at))
    instance.changed = lambda value, at: instance.calls.append(("changed", at))
    return browser_watch, instance


def deliver(instance, at, value=None, error=None):
    future = Future()
    future.set_result((at, value, error))
    instance.future = future
    instance._received(future)


def test_watch_logs_a_missing_refused_or_incompatible_service_once_per_change(caplog):
    browser_watch, instance = watch()
    with caplog.at_level(logging.DEBUG, logger=browser_watch.LOG.name):
        for at in range(10):
            deliver(instance, float(at), error=ConnectionRefusedError("refused"))
        for at in range(10, 20):
            deliver(instance, float(at), error=BrokerIncompatible(4))
        for at in range(20, 30):
            deliver(instance, float(at), error=OSError("Browser inventory unavailable"))
        deliver(instance, 30.0, value=dict(statuses=[]))
        deliver(instance, 31.0, error=FileNotFoundError("gone"))
    logged = [r for r in caplog.records if r.name == browser_watch.LOG.name and r.levelno > logging.DEBUG]
    assert len(logged) == 5, [r.getMessage() for r in logged]
    assert sum(r.exc_info is not None for r in logged) == 1, "One traceback, not one per poll"
    assert instance.calls[:10] == [("absent", float(at)) for at in range(10)]
    assert instance.calls[10:12] == [("incompatible", 10.0), ("unanswered", 10.0)]
    assert ("changed", 30.0) in instance.calls and instance.calls[-1] == ("absent", 31.0)
