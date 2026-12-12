# SPDX-License-Identifier: GPL-3.0-or-later
"""The app's one persistent link: pushed state, never polled; a lost service reads idle at once."""

import threading

import pytest

pytest.importorskip("gi")

from browser_fixture import Tap, wait_for  # noqa: E402

from cassini_talk.browser_service import BrowserService, request  # noqa: E402
from cassini_talk.call_history import CallHistory  # noqa: E402


def pump(condition, label, bound_ms=10000):
    """Run the main loop until the event arrives; the bound only fails a hang."""
    from gi.repository import GLib

    expired = []
    source = GLib.timeout_add(bound_ms, lambda: expired.append(True) or False)
    try:
        while not condition():
            assert not expired, label
            GLib.MainContext.default().iteration(True)
    finally:
        if not expired:
            GLib.source_remove(source)


@pytest.fixture
def private(tmp_path):
    service = BrowserService(
        tmp_path / "config.json",
        capture_parent=tmp_path / "library",
        tap_factory=Tap,
        history=CallHistory(tmp_path / "history.jsonl"),
        require_application=True,
    )
    path = tmp_path / "s/browser.sock"
    ready = threading.Event()
    worker = threading.Thread(target=service.serve, args=(path, ready), daemon=True)
    worker.start()
    assert ready.wait(10)
    yield service, path, worker
    service.close()
    worker.join(10)


def test_the_watch_merges_pushed_diffs_and_says_whether_automatic_recording_may_run(private):
    from cassini_talk.browser_watch import BrowserWatch

    service, path, _worker = private
    seen = []
    watch = BrowserWatch(seen.append, path=path)
    try:
        pump(lambda: seen and "identity" in seen[-1], "first state")
        request("configure", path=path, autoRecord=True)
        pump(lambda: seen[-1].get("autoRecord") is True, "pushed autoRecord")
        assert "identity" in seen[-1], "a diff merges into the whole state"
        wait_for(lambda: service.policy.auto, message="an active app lets automatic recording run")
        watch.pause()
        wait_for(lambda: not service.policy.auto, message="a paused app stops automatic recording")
        watch.resume()
        wait_for(lambda: service.policy.auto, message="a resumed app lets it run again")
    finally:
        watch.close()


def test_a_service_that_exits_reads_idle_at_once(private):
    from cassini_talk.browser_watch import BrowserWatch

    service, path, worker = private
    seen, absent = [], []
    watch = BrowserWatch(seen.append, path=path, absent=lambda: absent.append(True))
    try:
        pump(lambda: seen, "first state")
        service.close()
        worker.join(10)
        pump(lambda: absent, "the lost link is reported at once")
        assert watch.snapshot == {}
    finally:
        watch.close()
