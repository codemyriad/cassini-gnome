# SPDX-License-Identifier: GPL-3.0-or-later
"""The Linux fallback's two facts: does a browser hold a microphone, and an output stream?"""

import io
import json
import threading
from types import SimpleNamespace

from cassini_talk.call_policy import PIPEWIRE, CallPolicy
from cassini_talk.pipewire_watch import PipeWireWatch, _CallStreams, browser_streams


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
    watch = PipeWireWatch(lambda *state: (seen.append(state), changed.set()), run=run, popen=Process)
    try:
        listings["source-outputs"] = [stream()]
        listings["sink-inputs"] = [stream()]
        lines.write("Event 'new' on source-output #12\nEvent 'new' on sink-input #13\n")
        events.set()
        assert changed.wait(5)
        assert seen[0] == (True, True, True)
    finally:
        watch.close()


def test_unrelated_playback_does_not_extend_a_muted_call_or_prevent_the_next():
    streams = _CallStreams()
    policy = CallPolicy()
    old, call, other = [dict(stream(), index=i) for i in range(3)]

    def sample(ms, mic, outputs):
        return policy.pipewire(ms, *streams.update([stream()] if mic else [], outputs, ms / 1000))

    sample(0, False, [old])
    sample(10000, True, [old])
    sample(10500, True, [old, call])
    assert [a.key for a in policy.advance(12000)] == [PIPEWIRE]
    sample(40000, True, [old, call, other])
    sample(50000, False, [old, call, other])
    assert policy.advance(100000) == []  # Muted, still listening.
    sample(101000, False, [old, other])
    assert policy.advance(110999) == []
    (stop,) = policy.advance(111000)
    assert (stop.action, stop.key, stop.reason) == ("stop", PIPEWIRE, "callEnded")
    sample(120000, True, [old, other, dict(stream(), index=4)])
    assert [a.key for a in policy.advance(122000)] == [PIPEWIRE]


def test_call_playback_closes_before_microphone_with_background_music():
    streams = _CallStreams()
    music, call = [dict(stream(), index=i) for i in range(2)]
    streams.update([], [music], 0)
    streams.update([], [music, call], 9)
    assert streams.update([stream()], [music, call], 10) == (True, True, True)
    assert streams.update([stream()], [music], 100) == (True, True, False)
    assert streams.update([], [music], 101) == (False, True, False)


def test_playback_already_open_or_arriving_after_the_microphone():
    streams = _CallStreams()
    streams.update([], [stream()], 0)
    assert streams.update([stream()], [stream()], 10) == (True, True, True)
    assert streams.update([], [stream()], 30) == (False, True, True)
    assert streams.update([], [], 40) == (False, False, False)
    assert streams.update([stream()], [], 50) == (True, False, False)
    assert streams.update([stream()], [stream()], 60) == (True, True, True)


def test_delayed_call_output_replaces_preexisting_playback():
    streams = _CallStreams()
    music, call = [dict(stream(), index=i) for i in range(2)]
    streams.update([], [music], 0)
    streams.update([stream()], [music], 10)
    streams.update([stream()], [music, call], 15)
    assert streams.update([], [music, call], 80) == (False, True, True)
    assert streams.update([], [music], 90) == (False, True, False)


def test_explicit_stop_stays_blocked_until_all_browser_playback_ends():
    policy = CallPolicy()
    policy.pipewire(0, True, True, True)
    policy.advance(2000)
    policy.user_stop(3000, PIPEWIRE)
    policy.pipewire(4000, False, True, False)
    assert policy.call_started(15000, 2, "late") == []
    policy.pipewire(16000, True, True, True)
    assert policy.advance(20000) == []
    policy.pipewire(21000, False, False, False)
    policy.pipewire(22000, True, True, True)
    assert [a.key for a in policy.advance(24000)] == [PIPEWIRE]


def test_output_handoffs_before_and_during_mute():
    streams = _CallStreams()
    first, second, third, fourth = [dict(stream(), index=i) for i in range(4)]
    streams.update([stream()], [first], 0)
    streams.update([stream()], [first, second], 30)
    assert streams.update([stream()], [second], 30.5) == (True, True, True)
    assert streams.update([], [second], 60) == (False, True, True)
    assert streams.update([], [third], 70) == (False, True, True)
    assert streams.update([], [], 90) == (False, False, False)
    assert streams.update([], [fourth], 90.5) == (False, True, True)
    streams.update([], [], 100)
    assert streams.update([], [first], 110) == (False, True, False)


def test_late_notification_does_not_evict_reused_audio():
    streams = _CallStreams()
    call, chime = [dict(stream(), index=i) for i in range(2)]
    streams.update([], [call], 0)
    streams.update([stream()], [call], 10)
    streams.update([stream()], [call, chime], 60)
    assert streams.update([], [call], 61) == (False, True, True)


def test_slow_mic_release_does_not_readopt_unrelated_playback():
    streams = _CallStreams()
    music, call = [dict(stream(), index=i) for i in range(2)]
    streams.update([], [music], 0)
    streams.update([stream()], [music, call], 10)
    streams.update([stream()], [music], 30)
    assert streams.update([stream()], [music], 35) == (True, True, False)
    assert streams.update([], [music], 40) == (False, True, False)
