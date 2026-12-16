#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Actual Preferences switches, persisted portal binding and browser broker controls."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if os.environ.get("ZIRMETO_SCREENSHOT_ISOLATED") != "1" or os.environ.get("WAYLAND_DISPLAY"):
    raise SystemExit("Use build-aux/ux-screenshot.sh")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")
from dispatch_wait import dispatch_until  # noqa: E402
from gi.repository import Adw, Gio, Gst, Gtk  # noqa: E402

Gio.resources_register(Gio.Resource.load(str(Path(os.environ["ZIRMETO_TEST_BUILD"]) / "src/zirmeto.gresource")))
from zirmeto.browser_service import BrowserService, request, send_packet  # noqa: E402
from zirmeto.browser_service import connect as broker_connect  # noqa: E402
from zirmeto.folder_player import FolderPlayer  # noqa: E402
from zirmeto.library_window import LibraryWindow  # noqa: E402
from zirmeto.main import ZirmetoApplication  # noqa: E402
from zirmeto.player import Player  # noqa: E402

sys.path.insert(0, str(ROOT / "tests"))
from desktop_services import DesktopServices  # noqa: E402


def until(check):
    dispatch_until(check, "Settings GUI did not complete")


def labels(widget):
    values = [widget.get_text()] if isinstance(widget, Gtk.Label) else []
    child = widget.get_first_child()
    while child:
        values += labels(child)
        child = child.get_next_sibling()
    return values


def check_embedding_controls(dialog, state, events):
    from zirmeto import embedding_model as pin
    from zirmeto.strings import text

    confirmations = []
    assert dialog.embedding_row.get_title() == text("models.semanticSearch.name")
    dialog.embedding_action.emit("clicked")
    state.update(downloading=True, busy=True, percent=45)
    dialog.render_embedding()
    assert dialog.embedding_progress.get_visible() and dialog.embedding_progress.get_fraction() == 0.45
    dialog.embedding_action.emit("clicked")
    state.update(downloading=False, busy=False, downloaded=True)
    dialog.render_embedding()
    assert not dialog.embedding_progress.get_visible()
    assert dialog.embedding_action.has_css_class("flat")
    with patch.object(dialog, "_ask_remove", side_effect=lambda *args: confirmations.append(args)):
        dialog.embedding_action.emit("clicked")
    assert events == ["download", "cancel"]
    name, size, confirmed = confirmations.pop()
    assert (name, size) == (text("models.semanticSearch.name"), pin.INSTALLED_BYTES)
    confirmed()
    assert events[-1] == "remove"


with tempfile.TemporaryDirectory() as temporary:
    tmp = Path(temporary)
    subprocess.run([sys.executable, str(ROOT / "ux/library-vectors/make.py"), str(tmp / "fixtures")], check=True)
    schemas = tmp / "schemas"
    schemas.mkdir()
    shutil.copyfile(ROOT / "data/io.codemyriad.Zirmeto.gschema.xml", schemas / "io.codemyriad.Zirmeto.gschema.xml")
    subprocess.run(["glib-compile-schemas", str(schemas)], check=True)
    os.environ.update(
        GSETTINGS_SCHEMA_DIR=str(schemas),
        ZIRMETO_LIBRARY_DIR=str(tmp / "fixtures/main/root"),
        ZIRMETO_SCREENSHOT_ACTIVITY=str(tmp / "fixtures/main/activity.json"),
        ZIRMETO_SCREENSHOT_NOW="1793107080000",
    )
    connect = LibraryWindow._connect_player

    def private_connect(window):
        sink = Gst.ElementFactory.make("fakesink", None)
        sink.set_property("sync", True)
        if isinstance(window.player, FolderPlayer):
            window.player.audio_sink = sink
        elif isinstance(window.player, Player):
            window.player._pipeline.set_property("audio-sink", sink)
        connect(window)

    LibraryWindow._connect_player = private_connect
    service = BrowserService(tmp / "browser-config.json")
    ready = threading.Event()
    path = tmp / "broker/browser.sock"
    thread = threading.Thread(target=service.serve, args=(path, ready), daemon=True)
    thread.start()
    assert ready.wait(2)
    desktop = DesktopServices()
    app = ZirmetoApplication("com.gozirmeto.SettingsTest", "test", "development")
    # Exercise real startup without the screenshot/audio opt-out. Everything,
    # including the desktop portal service and browser profiles, is private.
    with patch.dict(os.environ):
        os.environ.pop("ZIRMETO_SCREENSHOT_ISOLATED", None)
        os.environ.pop("ZIRMETO_ISOLATED_AUDIO", None)
        app.register(None)
    assert app.global_shortcut is None, "Fresh startup must not ask for global shortcuts"
    assert not desktop.calls
    app.activate()
    window = app.get_active_window()
    until(lambda: not window._pending)
    # The app's one pushed link follows this private service instead of the default one.
    from zirmeto.browser_watch import BrowserWatch

    if app.browser_watch is not None:
        app.browser_watch.close()
    app.browser_watch = BrowserWatch(app._browser_changed, path=path, absent=app._browser_absent)
    from zirmeto.library import library_root
    from zirmeto.settings_dialog import SettingsDialog, path_caption

    state = dict(downloaded=False, error=False, busy=False, downloading=False, percent=0)
    events = []
    model = SimpleNamespace(
        snapshot=lambda: state,
        download=lambda: events.append("download"),
        cancel_download=lambda: events.append("cancel"),
        remove=lambda: events.append("remove"),
    )
    with patch.object(app, "embedding_models", model):
        dialog = SettingsDialog(app, service_path=path)
        check_embedding_controls(dialog, state, events)
    dialog.present(window)
    until(lambda: dialog._future is None and window.get_width() >= 1000)
    assert len(dialog.pages) == 4
    from gi.repository import Adw

    from zirmeto import i18n
    from zirmeto.strings import plural
    from zirmeto.strings import text as ux_text

    def switcher_tab_labels(root):
        found = []
        stack = [root]
        while stack:
            widget = stack.pop()
            if (
                isinstance(widget, Gtk.Label)
                and widget.get_width() > 0
                and widget.get_ancestor(Adw.ViewSwitcher) is not None
                and widget.get_ancestor(Adw.HeaderBar) is not None
            ):
                found.append(widget)
            child = widget.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        return found

    until(lambda: len(switcher_tab_labels(dialog)) == 4)
    for lang in i18n.LANGUAGES:
        with i18n.using_language(lang):
            for page_name, page in dialog.pages.items():
                page.set_title(ux_text("settings.tab." + page_name))
        frames = []
        window.add_tick_callback(lambda *_, seen=frames: (seen.append(1), len(seen) < 3)[1])
        window.queue_draw()
        until(lambda seen=frames: len(seen) >= 2)
        tab_labels = switcher_tab_labels(dialog)
        assert len(tab_labels) == 4
        assert not any(lbl.get_layout().is_ellipsized() for lbl in tab_labels), (
            f"Preferences tab truncated in {lang}: {[(lbl.get_text(), lbl.get_width()) for lbl in tab_labels]}"
        )
    for page_name, page in dialog.pages.items():
        page.set_title(ux_text("settings.tab." + page_name))
    until(lambda: dialog.pages["browserCompanion"].get_title() == "Browser companion")
    assert dialog.get_title() == "Preferences" and not dialog.get_search_enabled()
    # L-58 (D103 §1, D107 §1): one map; a heading (and description) above each card.
    shown = labels(dialog)
    for key in (
        "settings.recording.group.starting",
        "settings.recording.firstRecord.subtitle",
        "settings.recording.group.browser",
        "test.action",
        "settings.recording.test.descriptionShort",
        "settings.transcription.speech.heading",
        "models.keepTranscript",
        "models.builtIn",
        "settings.transcription.footnote",
        "settings.library.folder.title",
        "settings.library.folder.descriptionShort",
        "settings.library.deleted.caption",
        "settings.library.group.keepingCopy",
        "settings.library.zip.title",
        "settings.library.zip.subtitle",
        "settings.library.backUp.caption",
        "settings.browser.heading",
        "settings.browser.body",
        "companion.worksWith",
    ):
        assert ux_text(key) in shown, key
    from zirmeto.library_location import display_folder

    assert ux_text("companion.privacy.folder", folder=display_folder()) in shown
    # Replaced by D107: the line above Transcription, the backup row, "Deleted meetings", the Trash help
    # text (Help keeps it) and the "Without it" section.
    for key in (
        "settings.transcription.network.heading",
        "settings.transcription.privacyLine",
        "settings.recording.test.description",
        "settings.library.backUp.title",
        "settings.library.group.deleted",
        "settings.library.deleted.title",
        "help.trash.body",
        "companion.bodyShort",
        "companion.without.heading",
        "companion.without.body",
        "export.zip.all",
    ):
        assert ux_text(key) not in shown, key
    # Every page's sections sit 26 px apart (D107 §1).
    for page in dialog.pages.values():
        groups = []
        stack = [page]
        while stack:
            widget = stack.pop()
            if isinstance(widget, Adw.PreferencesGroup) and widget.get_visible() and widget.get_height() > 0:
                groups.append(widget)
            child = widget.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        if page.get_mapped() and len(groups) > 1:
            tops = sorted((g.compute_bounds(page)[1].get_y(), g.compute_bounds(page)[1].get_height()) for g in groups)
            gaps = {round(b[0] - (a[0] + a[1])) for a, b in zip(tops, tops[1:], strict=False)}
            assert gaps <= {26, 36}, (page.get_name(), gaps)  # The footnote adds 10 px above itself.
    assert dialog.test_button.get_label() == "Test"
    # D-1162 (L-90): never set up, so the note under the title reads "Needs the browser companion. Set it
    # up", the switch greyed and a red dot; every button and switch in a card, in the middle of its row.
    assert dialog.browser_meetings_note.get_label() == (
        'Needs the browser companion. <a href="zirmeto:browser-companion">Set it up</a>'
    )
    assert dialog.browser_meetings_note is not None and dialog.browser_meetings_note.get_text().endswith("Set it up")
    assert dialog.browser_set_up.get_visible() and dialog.browser_set_up.get_label() == "Set it up"
    assert dialog.test_row.get_title() == "Test recording" and dialog.test_button.get_parent() is not None
    assert all(w.get_valign() == Gtk.Align.CENTER for w in (dialog.change_shortcut, dialog.test_button))
    assert isinstance(dialog.test_row, Adw.ActionRow)
    # D-1162 (L-90): narrow keeps the tabs at the top (icons above short labels, "Browser" last).
    until(lambda: dialog.inline_tabs is not None)
    dialog._tabs_bar.set_reveal(True)
    assert dialog.inline_tabs.get_visible() and not dialog._tabs_bar.get_visible()
    assert dialog.pages["browserCompanion"].get_title() == "Browser"
    dialog._tabs_bar.set_reveal(False)
    assert not dialog.inline_tabs.get_visible() and dialog.pages["browserCompanion"].get_title() == "Browser companion"
    assert not dialog.browser_meetings_dot.get_visible() and not dialog.automatic.get_sensitive()
    # The card's title names this container's state (no browser here); not connected, so a red dot.
    assert dialog.browser_dot.has_css_class("status-dot-off"), dialog.browser.get_title()
    assert not dialog.browser_remove.get_visible()
    # D-1162 (L-90): "Not set up" without a connection state still has its action on the row.
    real_companion = dialog._companion
    dialog._companion = lambda: (None, False, False, [])
    dialog.render_browser()
    assert dialog.browser.get_title() == "Not set up"
    assert dialog.browser_add.get_visible() and dialog.browser_add.get_sensitive()
    assert dialog.browser_add.get_label() == "Add the browser companion"
    dialog._companion = real_companion
    dialog.render_browser()
    assert dialog.browser_meetings_note.emit("activate-link", "zirmeto:browser-companion")
    assert dialog.get_visible_page_name() == "browserCompanion"
    dialog.set_visible_page_name("recording")
    # "9 meetings · 263 MB": sized off the GTK thread, then shown under the folder path.
    until(lambda: dialog.library_stats is not None)
    meetings = len(window.snapshot.meetings)
    assert dialog.library_stats.startswith(f"{meetings} meetings · "), dialog.library_stats
    # D107 §1: the card is "Music › Zirmeto" (here the fixture folder) over its meetings and size.
    from zirmeto.storage_compat import OLD_LIBRARY

    unused = Path.home() / "Music" / OLD_LIBRARY
    unused.parent.mkdir(exist_ok=True)
    unused.symlink_to(tmp / "disconnected")
    dialog.render_folder()
    assert unused not in dialog.other_folders
    assert dialog.folder.get_title() == path_caption(library_root())
    assert dialog.folder.get_subtitle() == dialog.library_stats
    assert dialog.zip_button.get_sensitive() and not dialog.move_lines.get_visible()
    # Export… from Preferences works while the sidebar search is open, and its toasts land on the
    # Preferences dialog (the window's own overlay is behind it, under the modal scrim).
    app.settings_dialog = dialog
    preference_toasts = []
    dialog.add_toast = preference_toasts.append
    window._enter_search(focus=False)
    assert window.search_page is not None
    window._refresh_export()
    dialog.refresh_library()
    assert dialog.zip_button.get_sensitive(), "Search must not grey out Export all as ZIP"
    dialog.zip_button.emit("clicked")
    until(lambda: window.zip_export_dialog is not None and window.zip_export_dialog.get_mapped())
    zdialog = window.zip_export_dialog
    assert zdialog.get_child() is zdialog.toasts, "Export errors need an overlay inside the ZIP dialog"
    for check in zdialog.checks.values():
        check.set_active(False)
    first = zdialog.choices[0]
    zdialog.checks[first.key].set_active(True)
    zips = tmp / "zips"
    zips.mkdir()
    # Where the toast goes is under test here; batch-import.py drives the real export.
    from zirmeto import zip_export_dialog

    with patch.object(zip_export_dialog, "export_meetings_zip", lambda targets, folder, **_: folder / "Zirmeto.zip"):
        zdialog._start_export(zips, all_items=False)
        until(lambda: not zdialog.busy)
    assert zdialog.closed and zdialog.output is not None, (zdialog.closed, zdialog.output, zdialog.future)
    assert preference_toasts == [zdialog.success_toast]
    assert zdialog.success_toast.get_title() == plural("export.zip.done", 1)
    window.visible_toast("Shown on Preferences")
    assert preference_toasts[-1].get_title() == "Shown on Preferences"
    window._close_search()
    del dialog.add_toast
    assert dialog.explain.get_active()
    dialog.explain.set_active(False)
    assert app.recording_settings.get_boolean("skip-record-first")
    dialog.explain.set_active(True)
    assert not app.recording_settings.get_boolean("skip-record-first")
    assert dialog.shortcut.get_subtitle() == "Ctrl+Alt+R"
    assert not app.recording_settings.get_boolean("record-shortcut-enabled")
    # GTK can register the application with the portal before any shortcut request.
    desktop.calls[:] = [
        call
        for call in desktop.calls
        if not (call["method"] == "Register" and call["values"][0] == app.get_application_id())
    ]
    assert dialog.change_shortcut.get_sensitive() and not desktop.calls
    # Declining must leave opt-in false and allow another explicit attempt.
    desktop.denied = True
    dialog.change_shortcut.emit("clicked")
    until(lambda: app.global_shortcut and app.global_shortcut.error)
    assert not app.recording_settings.get_boolean("record-shortcut-enabled")
    dialog.refresh()
    assert dialog.change_shortcut.get_sensitive()
    desktop.denied = False
    dialog.change_shortcut.emit("clicked")
    pending = app.global_shortcut
    dialog.change_shortcut.emit("clicked")
    assert app.global_shortcut is pending, "Repeated clicks must not create overlapping sessions"
    until(lambda: app.global_shortcut.bound)
    assert app.recording_settings.get_boolean("record-shortcut-enabled")
    assert [c["method"] for c in desktop.calls] == ["CreateSession", "CreateSession", "ListShortcuts", "BindShortcuts"]
    desktop.shortcut_description = "Ctrl+Shift+R"
    dialog.change_shortcut.emit("clicked")
    until(lambda: app.global_shortcut.trigger_description == "Ctrl+Shift+R")
    dialog.refresh()
    assert dialog.shortcut.get_subtitle() == "Ctrl+Shift+R"
    assert app.recording_settings.get_string("record-shortcut-description") == "Ctrl+Shift+R"
    assert any(c["method"] == "ConfigureShortcuts" for c in desktop.calls)
    stale = request(path=path)
    dialog.automatic.set_active(True)
    app._browser_changed(stale)
    assert app._auto_recording_held, "An old poll undid an accepted auto-record choice"
    until(lambda: service.auto_record and dialog._future is None and app._auto_recording_pending is None)
    app._browser_changed(stale)
    assert app._auto_recording_held, "An old poll undid the completed preference write"
    assert json.loads((tmp / "browser-config.json").read_text())["autoRecord"] is True
    with broker_connect(path) as browser:
        stream = browser.makefile("rwb")
        send_packet(stream, dict(role="extension", browserName="Chromium"))
        send_packet(stream, dict(type="hello", version=1))
        send_packet(stream, dict(type="status", recording=False))
        until(lambda: request(path=path)["connectedBrowsers"] == 1)
        dialog.refresh()
        until(lambda: dialog.browser.get_title() == "Connected to Chromium")
        # D107 §1: a green dot and the browser, right of "Browser meetings" too; the switch is available.
        assert dialog.browser_dot.has_css_class("status-dot-connected")
        assert dialog.browser_meetings_status.get_label() == "Connected to Chromium"
        assert dialog.browser_meetings_dot.get_visible() and not dialog.browser_set_up.get_visible()
        assert dialog.automatic.get_sensitive()
        assert dialog.browser_remove.get_visible() and dialog.browser_remove.get_label() == "Remove…"
        assert not dialog.browser_add.get_visible() and not dialog.browser_add_local.get_visible()
        # Remove… opens the Extensions page (never really launched here) and shows the one-line how-to.
        from zirmeto import companion as companion_module

        opened = []
        with (
            patch.object(companion_module, "open_new_tab", lambda browser: opened.append(browser)),
            patch.object(companion_module, "check_browser_launch", lambda _process: None),
        ):
            dialog.browser_remove.emit("clicked")
            until(lambda: not dialog._removing)
        assert dialog.remove_help.get_visible()
        assert "On the Extensions page, find Zirmeto and click Remove." in labels(dialog)
        assert "Parakeet Ultra" not in labels(dialog) and "Tell speakers apart" not in labels(dialog)
        assert "In use for new meetings" in labels(dialog)
        assert "To check for updates. No meeting data is sent." not in labels(dialog)
        stream.close()
    with broker_connect(path) as unknown:
        stream = unknown.makefile("rwb")
        send_packet(stream, dict(role="extension"))
        send_packet(stream, dict(type="hello", version=1))
        send_packet(stream, dict(type="status", recording=False))
        until(lambda: request(path=path)["connectedBrowsers"] == 1)
        dialog.refresh()
        until(lambda: dialog.browser.get_title() == "Connected")
        stream.close()
    dialog.force_close()
    until(lambda: dialog.closed)
    # The second dialog is closed before its initial status delivery. Its
    # explicit choice must still be written after the observation is cancelled.
    second = SettingsDialog(app, service_path=path)
    second.present(window)
    until(lambda: second._future is None)
    assert second.automatic.get_active()
    second.refresh()
    second.automatic.set_active(False)
    second.force_close()
    until(lambda: second.closed and not service.auto_record and app._auto_recording_pending is None)
    assert not app._auto_recording_held
    assert json.loads((tmp / "browser-config.json").read_text())["autoRecord"] is False
    app.global_shortcut.close()
    restored = ZirmetoApplication("com.gozirmeto.SettingsRestoreTest", "test", "development")
    with patch.dict(os.environ):
        os.environ.pop("ZIRMETO_SCREENSHOT_ISOLATED", None)
        os.environ.pop("ZIRMETO_ISOLATED_AUDIO", None)
        restored.register(None)
    until(lambda: restored.global_shortcut and restored.global_shortcut.bound)
    assert restored.global_shortcut.trigger_description == "Ctrl+Shift+R"
    binding = [c for c in desktop.calls if c["method"] == "BindShortcuts"][-1]
    assert "preferred_trigger" not in binding["values"][1][0][1]
    restored.do_shutdown()
    desktop.close()
    window.close()
    app.do_shutdown()
    service.closed.set()
    thread.join(2)
    assert not thread.is_alive()
    print(
        "PASS Preferences: four pages, first-record binding, portal configure/cache, broker auto-record/status and immediate close"
    )
