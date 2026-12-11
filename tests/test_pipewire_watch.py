# SPDX-License-Identifier: GPL-3.0-or-later
"""The Linux fallback's two facts: does a browser hold a microphone, and an output stream?"""

import io
import json
import threading
from types import SimpleNamespace

from cassini_talk.pipewire_watch import PipeWireWatch, browser_streams


def stream(pid=4242, binary="chrome", **extra):
    return dict(properties={"application.process.id": str(pid), "application.process.binary": binary, **extra})


def test_only_a_browsers_own_streams_count():
    assert browser_streams([stream()], [stream(binary="chromium")], own_pid=1) == (True, True)
    assert browser_streams([stream(binary="firefox-esr")], [], own_pid=1) == (False, False)
    assert browser_streams([], [stream(binary="x", **{"application.name": "Brave"})], own_pid=1) == (False, True)


def test_cassinis_own_streams_and_monitors_are_not_the_browser():
    assert browser_streams([stream(pid=7)], [stream(pid=7)], own_pid=7) == (False, False)
    assert browser_streams([stream(**{"stream.monitor": "true"})], [], own_pid=1) == (False, False)


def test_malformed_listings_are_nothing():
    assert browser_streams(None, [dict(properties="x"), 3], own_pid=1) == (False, False)


def test_events_trigger_one_listing_and_changes_are_reported_once():
    listings = {"source-outputs": [], "sink-inputs": []}
    lines = io.StringIO()
    events = threading.Event()

    class Process:
        def __init__(self, *_args, **_kwargs):
            self.stdout = self

        def __iter__(self):
            events.wait(5)
            yield from lines.getvalue().splitlines(keepends=True)

        def terminate(self):
            pass

    def run(command, **_kwargs):
        return SimpleNamespace(returncode=0, stdout=json.dumps(listings[command[-1]]), stderr="")

    seen = []
    changed = threading.Event()
    watch = PipeWireWatch(lambda mic, output: (seen.append((mic, output)), changed.set()), run=run, popen=Process)
    try:
        listings["source-outputs"] = [stream()]
        listings["sink-inputs"] = [stream()]
        lines.write("Event 'new' on source-output #12\nEvent 'new' on sink-input #13\n")
        events.set()
        assert changed.wait(5)
        assert seen[0] == (True, True)
    finally:
        watch.close()
