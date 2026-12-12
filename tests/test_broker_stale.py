# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1406: an incompatible browser service is a status (brokerStale), logged once, never replaced."""

import logging
from types import SimpleNamespace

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


def run_watch(monkeypatch, outcomes):
    """Drive BrowserWatch's real reconnect loop through `outcomes`: an exception
    is a failed link, anything else one that a compatible service accepted."""
    pytest.importorskip("gi")
    from cassini_talk import browser_watch

    instance = object.__new__(browser_watch.BrowserWatch)
    remaining = list(outcomes)
    done = []  # The watch closes during the backoff after the last outcome.
    instance.closed = SimpleNamespace(is_set=lambda: bool(done), wait=lambda _s: remaining or done.append(True))
    instance.calls = []
    instance.absent = lambda: instance.calls.append("absent")
    instance.incompatible = lambda: instance.calls.append("incompatible")
    instance._failure = None
    instance.snapshot = {}

    def follow():
        outcome = remaining.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        instance._answered()
        instance.calls.append("followed")

    instance._follow = follow
    monkeypatch.setattr(browser_watch.GLib, "idle_add", lambda callback, *args: callback(*args))
    instance._run()
    return browser_watch, instance


def test_watch_logs_a_missing_refused_or_incompatible_service_once_per_change(monkeypatch, caplog):
    outcomes = [
        *(ConnectionRefusedError("refused") for _ in range(10)),
        *(BrokerIncompatible(4) for _ in range(10)),
        *(OSError("Application browser connection unavailable") for _ in range(10)),
        None,
        FileNotFoundError("gone"),
    ]
    with caplog.at_level(logging.DEBUG, logger="cassini_talk.browser_watch"):
        browser_watch, instance = run_watch(monkeypatch, outcomes)
    logged = [r for r in caplog.records if r.name == browser_watch.LOG.name and r.levelno > logging.DEBUG]
    assert len(logged) == 5, [r.getMessage() for r in logged]
    assert sum(r.exc_info is not None for r in logged) == 1, "One traceback, not one per reconnect"
    assert instance.calls[:10] == ["absent"] * 10
    assert instance.calls[10:30] == ["absent", "incompatible"] * 10, "An incompatible service is brokerStale"
    assert instance.calls[30:40] == ["absent"] * 10
    assert "followed" in instance.calls and instance.calls[-1] == "absent"
    assert "incompatible" not in instance.calls[40:]
