# SPDX-License-Identifier: GPL-3.0-or-later
"""D72 diagnostics and per-profile health never become recording policy."""

import pytest

from cassini_talk import browser_health as H
from cassini_talk.browser_connection import BrowserConnection as Controller

CAPS = ["multi-stream-v1", "tab-readiness-v1"]


def status(state="idle", tabs=None):
    return dict(state=state, tabs=[] if tabs is None else tabs, worker="ready", nativeControl="connected")


def tab(number=7, state="unavailable", **extra):
    return dict(tabId=number, state=state, hookSeen=True, relayAlive=False, **extra)


def peer(**extra):
    return dict(
        id="peer-1",
        browser="Chrome",
        capabilities=CAPS,
        diagnostics=dict(filesOk=True),
        browserHealth=status(),
        busyTabs=[],
        **extra,
    )


def test_diagnostics_reset_self_check_on_a_new_version_or_extension_instance():
    before = H.diagnostics(
        {}, dict(filesOk=True, extensionVersion="0.2.18", extensionInstance="old", installType="development")
    )
    assert H.diagnostics(before, {}) == before
    for key, new in [("extensionVersion", "0.2.20"), ("extensionInstance", "new")]:
        after = H.diagnostics(before, {key: new})
        assert "filesOk" not in after and "installType" not in after
    assert H.diagnostics(before, dict(filesOk=1))["filesOk"] is None


@pytest.mark.parametrize("check", [True, None, 0, 1, "true", "absent"])
def test_unknown_missing_or_malformed_diagnostics_do_not_block_done(check):
    raw = peer()
    if check == "absent":
        raw["diagnostics"].pop("filesOk")
    else:
        raw["diagnostics"]["filesOk"] = check
    assert H.setup_complete(H.read_peers([raw]))
    assert H.setup_complete(())  # A connected legacy broker can omit peer diagnostics.


def test_only_an_explicit_failed_file_check_blocks_done():
    raw = peer()
    raw["diagnostics"]["filesOk"] = False
    assert not H.setup_complete(H.read_peers([raw]))


def test_every_connected_profile_must_pass_and_version_is_not_feature_gating():
    a, b = peer(), peer()
    b["id"] = "second"
    a["diagnostics"]["extensionVersion"] = "0.2.2"
    assert H.setup_complete(H.read_peers([a, b]))
    b["diagnostics"]["filesOk"] = False
    assert not H.setup_complete(H.read_peers([a, b]))
    b["diagnostics"]["filesOk"] = True
    b["capabilities"] = ["tab-readiness-v1"]
    assert not H.setup_complete(H.read_peers([a, b]))


@pytest.mark.parametrize(
    "reported,bundled,expected",
    [
        ("0.2.18", "0.2.20", True),
        ("0.2.20.0", "0.2.20", False),
        ("0.3", "0.2.20", False),
        (None, "0.2.20", False),
        ("future", "0.2.20", False),
        ("０.２", "0.2.20", False),
    ],
)
def test_version_comparison_is_diagnostic_only(reported, bundled, expected):
    assert H.older(reported, bundled) is expected


@pytest.mark.parametrize("tabs", [[tab(True)], [tab(-1)], [tab(), tab()], [tab(state="future")], [tab()] * 101])
def test_malformed_health_is_unknown(tabs):
    assert H.health(status("unavailable", tabs)) is None


def test_reload_required_is_not_a_calls_v2_health_state():
    assert H.health(status("reloadRequired", [])) is None
    assert H.health(status("unavailable", [tab()]))["tabs"][0]["state"] == "unavailable"


def test_the_service_keeps_diagnostics_and_health_without_inventing_meetings(service):
    from browser_fixture import Companion, wait_for
    from browser_fixture import status as service_status

    hello = dict(filesOk=True, extensionVersion="0.2.46", extensionInstance="one")
    companion = Companion(service.path, capabilities=("calls-v2", *CAPS), hello=hello)
    try:
        companion.send(dict(type="status", recording=False, browserHealth=status("unavailable", [tab()])))
        value = wait_for(
            lambda: (peers := service_status(service)["browserPeers"]) and peers[0]["browserHealth"] and peers[0]
        )
        assert value["diagnostics"]["filesOk"] is True and value["diagnostics"]["extensionVersion"] == "0.2.46"
        assert value["browserHealth"]["state"] == "unavailable" and value["browserHealth"]["tabs"][0]["tabId"] == 7
        assert service_status(service)["meetings"] == [] and not service.captures
    finally:
        companion.close()


def test_setup_controller_notifies_on_health_changes_and_drops_disconnected_peers():
    changed = []
    controller = Controller(
        lambda: changed.append(True), later=lambda *_: 1, post=lambda *_: None, cancel=lambda *_: None
    )
    snapshot = dict(connectedBrowsers=1, browserNames=["Chrome"], browserPeers=[peer()])
    controller.observe(snapshot)
    count = len(changed)
    controller.observe(snapshot)
    assert len(changed) == count
    snapshot["browserPeers"][0]["diagnostics"]["filesOk"] = False
    controller.observe(snapshot)
    assert len(changed) == count + 1 and not H.setup_complete(controller.snapshot()["peers"])
    controller.observe(dict(connectedBrowsers=0, browserNames=[]))
    assert controller.snapshot()["peers"] == ()
    controller.close()
