# SPDX-License-Identifier: GPL-3.0-or-later
"""Which meetings record or save: the service's pushed state, never file timestamps."""

from types import SimpleNamespace

import pytest

pytest.importorskip("gi")
from browser_fixture import asked_audio, wait_for  # noqa: E402
from test_library import capture  # noqa: E402
from test_voice_application import application_class  # noqa: E402, F401

from cassini_talk.capture_activity import (  # noqa: E402
    BrowserActivity,
    application_activity,
    browser_activity,
    read_browser_activity,
    recorder_activity,
)


def test_the_real_service_reports_a_recording_then_its_save(service):
    audio = asked_audio(service, service.path, "activity", microphone=False)
    try:
        path = audio.started["path"]
        audio.remote()
        activity, connected, paths = read_browser_activity(service.path, with_paths=True)
        (identifier,) = activity
        assert activity == {identifier: "recording"} and paths == {identifier: path} and not connected
        service.registry.get("activity").stop(reason="user")
        wait_for(lambda: read_browser_activity(service.path) == {}, message="saved")
    finally:
        audio.close()


def test_no_service_reads_idle(tmp_path):
    assert read_browser_activity(tmp_path / "absent.sock", with_connection=True) == ({}, False)


def test_only_library_sessions_count_and_saving_is_its_own_phase(tmp_path):
    session = capture(tmp_path)
    identifier = session.manifest["id"]
    snapshot = dict(
        connectedBrowsers=1,
        statuses=[
            dict(recording=False, stopping=True, path=str(session.directory)),
            dict(recording=True, path="/tmp/Recording-not-a-uuid"),
            dict(recording=True, path=None),
        ],
    )
    assert browser_activity(snapshot) == ({identifier: "saving"}, True, {identifier: str(session.directory)})


def test_a_window_follows_the_apps_pushed_state_and_hears_only_changes(tmp_path):
    session = capture(tmp_path)
    identifier = session.manifest["id"]
    changes = []
    live = dict(statuses=[dict(recording=True, path=str(session.directory))])
    activity = BrowserActivity(lambda: changes.append(dict(activity.snapshot)), snapshot={})
    activity.update(live)
    activity.update(dict(live))
    activity.update(dict(statuses=[]))
    assert changes == [{identifier: "recording"}, {}]
    activity.close()
    activity.update(live)
    assert len(changes) == 2


def test_a_stop_in_flight_reads_saving_at_once(tmp_path):
    session = capture(tmp_path)
    identifier = session.manifest["id"]
    app = SimpleNamespace(
        _browser_snapshot=dict(statuses=[dict(recording=True, path=str(session.directory))]),
        _browser_stops={str(session.directory)},
        get_windows=lambda: [],
    )
    assert application_activity(app) == {identifier: "saving"}
    app._browser_stops = {None}  # Stop all
    assert application_activity(app) == {identifier: "saving"}


def test_a_returned_stop_reads_saving_until_the_service_pushes_it_stopping_or_gone(tmp_path, application_class):  # noqa: F811
    session = capture(tmp_path)
    identifier, path = session.manifest["id"], str(session.directory)
    app = SimpleNamespace(
        _browser_snapshot=dict(statuses=[dict(recording=True, path=path)]),
        _browser_stops=set(),
        _browser_stopped={path},
        get_windows=lambda: [],
    )
    prune = application_class._prune_browser_stopped.__get__(app)
    prune(app._browser_snapshot)  # The push that raced the reply still says recording.
    assert application_activity(app) == {identifier: "saving"}
    app._browser_snapshot = dict(statuses=[dict(recording=True, stopping=True, path=path)])
    prune(app._browser_snapshot)
    assert not app._browser_stopped and application_activity(app) == {identifier: "saving"}
    app._browser_snapshot = dict(statuses=[])
    prune(app._browser_snapshot)
    assert application_activity(app) == {}


def test_native_identity_only_comes_from_controller_owned_session(tmp_path):
    session = capture(tmp_path)
    recorder = SimpleNamespace(pipeline=object(), session=session, stopping=False)
    window = SimpleNamespace(recorder=recorder)
    assert recorder_activity([window]) == {session.manifest["id"]: "recording"}
    recorder.stopping = True
    assert recorder_activity([window]) == {session.manifest["id"]: "saving"}
    recorder.pipeline = None
    assert recorder_activity([window]) == {session.manifest["id"]: "saving"}
    recorder.stopping = False
    recorder.starting = True
    recorder._stop_requested = True
    assert recorder_activity([window]) == {session.manifest["id"]: "saving"}
    recorder.starting = False
    assert recorder_activity([window]) == {}
    recorder._stop_requested = False
    assert recorder_activity([window]) == {}
    standalone = SimpleNamespace(
        recorder=SimpleNamespace(pipeline=object(), path=str(tmp_path / "cassini-2026-10-27.opus"), stopping=False)
    )
    assert not recorder_activity([standalone]), "Standalone audio must never acquire an invented Library UUID"

    from cassini_talk.capture_guard import capture_saving_only

    second = capture(tmp_path)
    app = SimpleNamespace(
        native_captures={"one": SimpleNamespace(pipeline=object(), session=session, stopping=False)},
        _browser_snapshot=dict(statuses=[dict(recording=True, stopping=False, path=str(second.directory))]),
        _browser_stops=set(),
        get_windows=lambda: [],
    )
    assert not capture_saving_only(app)
    app.native_captures["one"]._stop_requested = True
    assert not capture_saving_only(app), "Second browser capture still records"
    app._browser_stops.add(str(second.directory))
    assert capture_saving_only(app), "All active captures are now saving"
