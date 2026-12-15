#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise real GTK controls and the last transcription hold on an isolated display."""

import os
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import gi

if os.environ.get("CASSINI_SCREENSHOT_ISOLATED") != "1" or os.environ.get("WAYLAND_DISPLAY"):
    raise SystemExit("Use build-aux/ux-screenshot.sh")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from dispatch_wait import dispatch_until  # noqa: E402
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from cassini_talk import summary_models, summary_service  # noqa: E402
from cassini_talk.main import CassiniApplication  # noqa: E402
from cassini_talk.settings_dialog import SettingsDialog  # noqa: E402
from cassini_talk.strings import text  # noqa: E402
from cassini_talk.summary_widgets import SummaryPanel  # noqa: E402


def descendants(widget):
    yield widget
    for child in widget:
        yield from descendants(child)


def open_settings(service, ask_remove=None):
    page = Adw.PreferencesPage()
    dialog = SimpleNamespace(
        pages={"transcription": page},
        app=SimpleNamespace(summaries=service, speech_models=None, writing_available=True),
        _ask_remove=ask_remove,
        _speech_selected=Mock(),
        _speakers_models=Mock(),
    )
    SettingsDialog._transcription(dialog)
    window = Gtk.Window(child=page, default_width=640, default_height=680)
    window.present()
    group = next(
        w
        for w in descendants(page)
        if isinstance(w, Adw.PreferencesGroup)
        and w.get_title() == text("titles.name" if service.titles_only else "summary.title")
    )
    button = next(
        w
        for w in descendants(group)
        if isinstance(w, Gtk.Button) and w.get_label() in (text("models.download"), text("common.cancel"))
    )
    return window, button, next(w for w in descendants(group) if isinstance(w, Gtk.Spinner))


def controls():
    meeting = SimpleNamespace(
        directory=Path("fixture"),
        metadata_editable=True,
        lifecycle="saved",
        transcript="done",
        words=[1],
        payload_sha256="digest",
        published_missing=False,
        local_summary="",
    )
    page = SimpleNamespace(meeting=meeting, window=SimpleNamespace(_external_meeting=False), seek_to=Mock())
    service = Mock(jobs={}, errors={})
    panel = SummaryPanel(page, service)
    panel.refresh()
    assert panel.button.get_label() == text("summary.summarize")
    panel.button.emit("clicked")
    service.start.assert_called_once_with(meeting.directory)
    service.jobs[meeting.directory] = True
    panel.refresh()
    assert panel.spinner.get_spinning() and panel.button.get_label() == text("common.cancel")
    panel.button.emit("clicked")
    service.cancel.assert_called_once_with(meeting.directory)
    service.jobs.clear()
    meeting.local_summary = "## Tasks\n- [ ] Plan (1:38)\n- [x] Done [01:02:03]\n- Notes <script>"
    panel.refresh()
    assert panel.button.get_label() == text("summary.regenerate")
    markup = panel.body.get_label()
    for part in (
        "<b>Tasks</b>",
        "☐ Plan",
        "☑ Done",
        "• Notes &lt;script&gt;",
        'href="seek:98000"',
        'href="seek:3723000"',
    ):
        assert part in markup, markup
    panel.body.emit("activate-link", "seek:98000")
    page.seek_to.assert_called_once_with(98000)


def handoff():
    calls = []
    app = Mock(_transcription_generation=1, _summary_pending=set(), _quitting=False, _transcription_holds=1)
    app.get_windows.return_value = []
    app.release.side_effect = lambda: calls.append("release")
    app.hold.side_effect = lambda: calls.append("hold")
    settings = Mock()
    settings.get_string.return_value = "auto"
    service = app.summaries = summary_service.SummaryService(
        ".", settings, GLib.idle_add, lambda: CassiniApplication._summary_changed(app), lambda: False, "dev", app
    )
    entered = Event()

    def generate(_directory, _weights, _tier, automatic, token, *_):
        assert automatic
        entered.set()
        token.wait()
        return ""

    def download(_directory, _version, _id, token):
        token.wait()

    with (
        patch.object(summary_service, "generate", generate),
        patch.object(summary_models, "inspect_models", return_value=(None, "missing", "test")),
        patch.object(summary_models, "download", download),
    ):
        try:
            path = Path("fixture")
            CassiniApplication._queue_summary(app, 1, path)
            CassiniApplication._transcription_finished(app, 1)
            assert calls == ["hold", "release"] and entered.wait(10)
            window, button, _ = open_settings(service)
            dispatch_until(button.get_sensitive)
            button.emit("clicked")
            window.destroy()
            window, button, spinner = open_settings(service)
            dispatch_until(spinner.get_spinning)
            assert button.get_label() == text("common.cancel") and button.get_sensitive()
            token = service.download_cancel
            button.emit("clicked")
            assert token.is_set()
            dispatch_until(lambda: not spinner.get_spinning())
            window.destroy()
            service.cancel(path)
            dispatch_until(lambda: not service.jobs)
            assert calls == ["hold", "release", "release"]
        finally:
            service.close()


def normal_settings():
    app = Mock()
    service = summary_service.SummaryService(".", None, GLib.idle_add, Mock(), lambda: False, "dev", app)
    confirm = Mock()
    with (
        patch.object(summary_models, "title_status", return_value=summary_models.TitleStatus(False, "")) as status,
        patch.object(summary_models, "download") as download,
        patch.object(summary_models, "remove_title") as remove,
    ):
        window, button, spinner = open_settings(service, confirm)
        try:
            dispatch_until(button.get_sensitive)
            download.assert_not_called()
            status.return_value = summary_models.TitleStatus(True, "titles.ram")
            button.emit("clicked")
            dispatch_until(lambda: button.get_label() == text("models.remove"))
            assert button.get_sensitive() and download.call_args.args[2] == summary_models.TITLE_ID
            button.emit("clicked")
            remove.assert_not_called()
            status.return_value = summary_models.TitleStatus(False, "titles.disk")
            confirm.call_args.args[2]()
            dispatch_until(lambda: not spinner.get_spinning())
            remove.assert_called_once()
            assert not button.get_sensitive() and button.get_label() == text("models.download")
            service.download_error = "offline"
            service._notify_models()
            dispatch_until(lambda: not spinner.get_spinning())
            row = button.get_ancestor(Adw.ActionRow)
            assert text("titles.disk") in row.get_subtitle()
        finally:
            window.destroy()
            service.close()


Adw.init()
normal_settings()
controls()
handoff()
