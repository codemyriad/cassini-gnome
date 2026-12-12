# SPDX-License-Identifier: GPL-3.0-or-later
"""calls-v2 policy-vectors.json against the production policy (D-1443)."""

import json
from pathlib import Path

import pytest

from cassini_talk import call_policy
from cassini_talk.call_policy import PIPEWIRE, CallPolicy

VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "browser-protocol/conformance/calls/policy-vectors.json").read_text()
)


def run(case):
    policy = CallPolicy(auto=case.get("autoRecord", True), linux=case.get("platform", "linux") == "linux")
    actions = []
    for step in case["steps"]:
        now = step["atMs"]
        if "callStarted" in step:
            actions += policy.call_started(now, step["callStarted"]["tabId"], step["callStarted"]["callId"])
        elif "callEnded" in step:
            event = step["callEnded"]
            actions += policy.call_ended(now, event["tabId"], event["callId"], event["reason"])
        elif "meetings" in step:
            actions += policy.meetings(now, {row["tabId"]: row.get("callId") for row in step["meetings"]})
        elif "userRecord" in step:
            actions += policy.user_record(now, step["userRecord"], step.get("callId"))
        elif "userStop" in step:
            actions += policy.user_stop(now, step["userStop"])
        elif "userDiscard" in step:
            actions += policy.user_stop(now, step["userDiscard"], discard=True)
        elif "remoteSpeech" in step:
            actions += policy.speech(now, step["remoteSpeech"])
        elif "localSpeech" in step:
            actions += policy.speech(now, step["localSpeech"], remote=False)
        elif "pipewire" in step:
            actions += policy.pipewire(now, step["pipewire"]["mic"], step["pipewire"]["output"])
        else:
            assert step.get("tick") or step.get("disconnected"), step
            actions += policy.advance(now)
    return [action.vector() for action in actions]


def test_constants_match_the_vectors():
    for name, value in VECTORS["constants"].items():
        assert getattr(call_policy, name) == value


@pytest.mark.parametrize("case", VECTORS["cases"], ids=[case["name"] for case in VECTORS["cases"]])
def test_policy_vector(case):
    assert run(case) == case["expect"]


def test_mac_platform_never_takes_the_pipewire_route():
    for case in VECTORS["cases"]:
        mac = run({**case, "platform": "mac"})
        assert all(action["route"] == "browser" for action in mac)


def test_next_due_names_the_reload_hold_and_the_fallback_timers():
    policy = CallPolicy()
    assert policy.next_due() is None
    policy.call_started(0, 2, "a")
    policy.call_ended(1000, 2, "a", "reloaded")
    assert policy.next_due() == 31000
    assert [a.vector() for a in policy.advance(31000)] == [
        {"atMs": 31000, "action": "stop", "route": "browser", "tabId": 2, "reason": "pageGone"},
        {"atMs": 31000, "action": "discard", "route": "browser", "tabId": 2},
    ]
    policy.pipewire(40000, True, True)
    assert policy.next_due() == 42000
    assert [a.key for a in policy.advance(42000)] == [PIPEWIRE]


def test_an_externally_ended_recording_frees_its_tab():
    policy = CallPolicy()
    policy.call_started(0, 2, "a")
    policy.ended(5, 2)
    assert policy.recording(2) is None
    assert policy.call_started(10, 2, "a")[0].action == "start"


def test_ending_an_earlier_recording_leaves_the_tabs_next_one():
    """A late failure of one recording names its serial: it never ends the next."""
    policy = CallPolicy()
    (first,) = policy.call_started(0, 2, "a")
    stop = policy.call_ended(10, 2, "a", "peersClosed")[0]
    (second,) = policy.call_started(20, 2, "b")
    assert stop.serial == first.serial != second.serial
    assert policy.ended(30, 2, first.serial) == []
    assert policy.serial(2) == second.serial and policy.recording(2)["callId"] == "b"
    policy.ended(40, 2, second.serial)
    assert policy.recording(2) is None


def test_an_automatic_start_that_failed_is_not_retried_for_the_same_call():
    policy = CallPolicy()
    (start,) = policy.call_started(0, 2, "a")
    assert policy.start_failed(5, 2, start.serial) == [] and policy.recording(2) is None
    assert policy.meetings(10, {2: "a"}) == [] and policy.call_started(20, 2, "a") == []
    # A new call is tried; a disconnect (remember=False) does not hold its call back.
    (start,) = policy.call_started(30, 2, "b")
    policy.start_failed(35, 2, start.serial, remember=False)
    assert policy.meetings(40, {2: "b"})[0].action == "start"
    # The user's Record is the explicit retry.
    policy.start_failed(45, 2, policy.serial(2))
    assert policy.user_record(50, 2, "b")[0].action == "start"


def test_a_failed_fallback_start_waits_for_the_browser_to_release_its_streams():
    policy = CallPolicy()
    policy.pipewire(0, True, True)
    (start,) = policy.advance(call_policy.FALLBACK_START_MS)
    assert start.key == PIPEWIRE
    policy.start_failed(2500, PIPEWIRE, start.serial)
    assert policy.next_due() is None and policy.advance(100000) == []
    policy.pipewire(100001, False, False)
    policy.pipewire(100002, True, True)
    assert policy.next_due() == 100002 + call_policy.FALLBACK_START_MS


def test_a_continuation_names_the_recording_it_continues():
    policy = CallPolicy()
    (start,) = policy.call_started(0, 2, "a")
    policy.call_ended(10, 2, "a", "reloaded")
    (cont,) = policy.call_started(20, 2, "a2")
    assert cont.action == "continue" and cont.call_id == "a2" and cont.serial == start.serial


def test_speech_heard_but_not_yet_reported_keeps_an_ending_call():
    """Speech reaches speech() through a worker; a callEnded may come first.
    The evidence of what the recording heard decides, for its serial only."""
    heard = set()
    policy = CallPolicy(evidence=lambda key, serial: (serial in heard, False))
    (start,) = policy.call_started(0, 2, "a")
    heard.add(start.serial)
    assert [a.action for a in policy.call_ended(1200, 2, "a", "peersClosed")] == ["stop"]
    # Another recording's speech is not this one's.
    policy.call_started(2000, 2, "b")
    assert [a.action for a in policy.call_ended(3000, 2, "b", "peersClosed")] == ["stop", "discard"]


def test_a_fallback_that_heard_speech_is_never_superseded_by_a_late_hook():
    heard = set()
    policy = CallPolicy(evidence=lambda key, serial: (False, serial in heard))
    policy.pipewire(0, True, True)
    (start,) = policy.advance(call_policy.FALLBACK_START_MS)
    heard.add(start.serial)
    assert policy.call_started(3000, 2, "a") == []
    assert policy.recording(PIPEWIRE) is not None and (2, "a") in policy.suppressed


def test_a_late_speech_report_never_marks_the_tabs_next_recording():
    policy = CallPolicy()
    (first,) = policy.call_started(0, 2, "a")
    policy.call_ended(10, 2, "a", "peersClosed")
    policy.call_started(20, 2, "b")
    policy.speech(30, 2, serial=first.serial)
    assert [a.action for a in policy.call_ended(40, 2, "b", "peersClosed")] == ["stop", "discard"]
