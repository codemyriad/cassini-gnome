#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Private-display integration: production model, widgets and application actions."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

if os.environ.get("ZIRMETO_SCREENSHOT_ISOLATED") != "1" or os.environ.get("WAYLAND_DISPLAY"):
    raise SystemExit("Use build-aux/ux-screenshot.sh")

ROOT = Path(__file__).resolve().parents[2]
build = Path(os.environ["ZIRMETO_TEST_BUILD"]).resolve()
sys.path.insert(0, str(ROOT / "src"))
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")
from dispatch_wait import dispatch_until  # noqa: E402
from gi.repository import Adw, Gio, Gst, Gtk, Pango  # noqa: E402

Gio.resources_register(Gio.Resource.load(str(build / "src/zirmeto.gresource")))
from zirmeto.folder_player import FolderPlayer  # noqa: E402
from zirmeto.library_window import LibraryWindow  # noqa: E402
from zirmeto.main import ZirmetoApplication  # noqa: E402
from zirmeto.player import Player  # noqa: E402
from zirmeto.strings import text  # noqa: E402


def until(check):
    dispatch_until(check, "Library GUI did not complete")


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from walk(child)
        child = child.get_next_sibling()


def menu_actions(model):
    for index in range(model.get_n_items()):
        action = model.get_item_attribute_value(index, "action", None)
        if action:
            yield action.get_string()
        for link in ("section", "submenu"):
            child = model.get_item_link(index, link)
            if child:
                yield from menu_actions(child)


with tempfile.TemporaryDirectory() as tmp:
    fixtures = Path(tmp) / "fixtures"
    subprocess.run([sys.executable, str(ROOT / "ux/library-vectors/make.py"), str(fixtures)], check=True)
    os.environ.pop("ZIRMETO_LIBRARY_DIR", None)
    link = Path.home() / "Music/Cassini"
    link.parent.mkdir(exist_ok=True)
    target = fixtures / "main/root"
    disconnected = target.rename(target.with_name("disconnected"))
    link.symlink_to(target, target_is_directory=True)
    os.environ["ZIRMETO_SCREENSHOT_ACTIVITY"] = str(fixtures / "main/activity.json")
    os.environ["ZIRMETO_SCREENSHOT_NOW"] = "1793107080000"
    schema_dir = Path(tmp) / "schemas"
    schema_dir.mkdir()
    shutil.copyfile(ROOT / "data/io.codemyriad.Zirmeto.gschema.xml", schema_dir / "io.codemyriad.Zirmeto.gschema.xml")
    subprocess.run(["glib-compile-schemas", str(schema_dir)], check=True)
    os.environ["GSETTINGS_SCHEMA_DIR"] = str(schema_dir)
    app = ZirmetoApplication("com.gozirmeto.LibraryTest", "test", "development")
    app.register(None)
    assert app._watchdog is not None and app._watchdog._thread is None
    assert not app._startup_finished
    for model in (app.speech_models, app.diarization_models, app.voice_models):
        if model is not None:
            assert not model._inspect_started
    app.activate()
    window = next(w for w in app.get_windows() if isinstance(w, LibraryWindow))
    until(lambda: window.get_mapped() and window.offline.get_mapped() and app._startup_finished)
    assert window.root_box.get_visible_child_name() == "offline"
    assert window.offline.get_text() == text("errors.libraryOffline.line")
    assert not (link.parent / "Zirmeto").exists()
    disconnected.rename(target)
    until(lambda: window.root_box.get_visible_child_name() == "library" and len(window.snapshot.meetings) == 9)
    assert app._watchdog._thread is not None and app._watchdog._thread.is_alive()
    for model in (app.speech_models, app.diarization_models, app.voice_models):
        if model is not None:
            until(lambda model=model: not model.snapshot()["busy"])
    assert window.get_title() == text("app.name") == "Zirmeto"
    assert len(window.snapshot.meetings) == 9
    assert window.selected.title == "Budget review"
    assert window.selected.words and window.meeting_page is not None
    assert window.meeting_page.meeting.key == window.selected.key, "Folders mount the Meeting view in the right pane"
    assert window.root_box.get_visible_child_name() == "library"
    assert window.capture_header.get_visible_child_name() == "live"
    assert window.live_timer.get_label() == "12:48" and not window.live_stop.get_sensitive()
    from painted import painted_node
    from PIL import Image

    from zirmeto.tokens import token

    until(lambda: window.live_stop.get_width() > 20)
    node = painted_node(window)
    texture = window.get_renderer().render_texture(node, node.get_bounds())
    shot_path = Path(tmp) / "library-live-stop.png"
    assert texture.save_to_png(str(shot_path))
    ok, stop_bounds = window.live_stop.compute_bounds(window)
    assert ok
    stop_rgb = (
        Image.open(shot_path)
        .convert("RGB")
        .getpixel((int(stop_bounds.get_x() + 10), int(stop_bounds.get_y() + stop_bounds.get_height() / 2)))
    )
    record_hex = token("record", dark=False).lstrip("#")
    expected_rgb = tuple(int(record_hex[i : i + 2], 16) for i in (0, 2, 4))
    assert all(abs(a - b) <= 6 for a, b in zip(stop_rgb, expected_rgb, strict=True)), (
        f"Static live Stop pill washed out: got {stop_rgb}, expected {expected_rgb}"
    )
    labels = [w.get_label() for w in walk(window.rows) if isinstance(w, Gtk.Label)]
    assert "Listening inside your browser" in labels
    assert "47 min" in labels
    assert "47 min · the audio is ready to play" not in labels
    assert not any(value.startswith("“") and value.endswith("”") for value in labels), "L-53 removes row quote lines"
    assert not any(value.startswith("47 min · Marta") for value in labels)
    assert "·" in labels
    assert "Marta, Dario, Speaker 3" in labels
    assert window.search_entry.get_mapped() and window.search_entry.get_placeholder_text() == text(
        "search.field.placeholder"
    )
    assert window.import_audio_button.get_mapped() and window.import_audio_button.get_tooltip_text() == text(
        "import.action"
    )
    assert window.drop_footer.get_mapped() and window.drop_footer_label.get_label() == text("import.drop.rest")
    assert not any(
        isinstance(w, Gtk.Button) and w.get_action_name() == "win.search" for w in walk(window.sidebar_header)
    ), "L-21 removes sidebar search toggle button"
    assert not any(value.startswith("colour-") for w in walk(window.meeting_page) for value in w.get_css_classes())
    assert window.play_button.get_sensitive(), "Saved folders with known offsets can play"
    window.player.shutdown()
    sink = Gst.ElementFactory.make("fakesink", None)
    sink.set_property("sync", True)
    window.player = FolderPlayer(audio_sink=sink)
    window._connect_player()
    window.play_button.emit("clicked")
    until(lambda: window.player.playing and window.player.position > 0)
    assert window.player.duration == 3120000
    window.activate_action("win.play-pause", None)
    assert not window.player.playing
    window.play_button.emit("clicked")
    until(lambda: window.player.playing)
    assert "Marta" in [w.get_label() for w in walk(window.meeting_page.speakers) if isinstance(w, Gtk.Label)]
    auto = [w for w in walk(window.meeting_page.speakers) if isinstance(w, Gtk.Label) and w.get_label() == "auto"]
    assert not auto  # an imported recognised name has no saved local voice
    app.activate()
    assert sum(isinstance(w, LibraryWindow) for w in app.get_windows()) == 1
    assert app.lookup_action("new-window") is None
    assert app.lookup_action("browser-meetings") is None
    assert app.get_accels_for_action("app.browser-meetings") == []
    menus = [w.get_menu_model() for w in walk(window) if isinstance(w, Gtk.MenuButton)]
    assert all("app.browser-meetings" not in set(menu_actions(m)) for m in menus if m)
    primary = next(
        w
        for w in walk(window)
        if isinstance(w, Gtk.MenuButton)
        and w.get_mapped()
        and w.get_menu_model()
        and "app.shortcuts" in set(menu_actions(w.get_menu_model()))
    )
    primary_actions = set(menu_actions(primary.get_menu_model()))
    assert "app.open" in primary_actions and "win.export" not in primary_actions, (
        "L-23/L-25: Import audio… stays in ☰ while per-meeting Export… moves to the meeting header bar"
    )
    primary.popup()
    until(primary.get_popover().get_mapped)
    item = next(
        w
        for w in walk(primary.get_popover())
        if w.__gtype__.name == "GtkModelButton"
        and any(isinstance(child, Gtk.Label) and child.get_text() == "Keyboard shortcuts" for child in walk(w))
    )
    assert item.is_sensitive() and item.activate(), "Activate through the actual primary-menu item"
    until(lambda: app.shortcuts_dialog is not None and app.shortcuts_dialog.get_mapped())
    shortcuts = app.shortcuts_dialog
    assert app.get_accels_for_action("app.shortcuts") == ["<Control>question"]
    app.activate_action("shortcuts", None)
    assert app.shortcuts_dialog is shortcuts, "Repeated invocation must not stack dialogs"
    shortcut_labels = [w.get_text() for w in walk(shortcuts) if isinstance(w, Gtk.Label)]
    assert "Back 10 seconds" in shortcut_labels and "Forward 10 seconds" in shortcut_labels
    assert {"Import audio…", "Export…", "Start or stop recording from anywhere", "Find in this meeting"} <= set(
        shortcut_labels
    ), "L-66: the dialog lists HARMONY section 8"
    assert not {"Open a Meeting", "Export Transcript", "Show Shortcuts", "Rename…"} & set(shortcut_labels)
    shortcuts.close()
    until(lambda: app.shortcuts_dialog is None)
    # Idle/live-clock ticks and equivalent snapshots retain widget identity,
    # selection, focus and scroll rather than tearing down the Library.
    first_row = window.rows.get_selected_row()
    detail = window.meeting_page
    first_row.grab_focus()
    focus = window.get_focus()
    for _ in range(3):
        window._updated(window.snapshot)
        window._update_live()
    assert window.rows.get_selected_row() is first_row
    assert window.meeting_page is detail
    assert window.get_focus() is focus
    selected_dir = window.selected.directory
    metadata = selected_dir / "meeting.json"
    value = json.loads(metadata.read_text())
    value["title"] = "Budget review updated"
    temporary = metadata.with_suffix(".tmp")
    temporary.write_text(json.dumps(value))
    temporary.replace(metadata)
    until(lambda: window.selected is not None and window.selected.title == "Budget review updated")
    assert window.selected.directory == selected_dir, "Monitor updates must preserve selection"
    received = next(w for w in walk(window.rows) if hasattr(w, "meeting") and w.meeting.origin == "received")
    window.rows.select_row(received)
    assert window.selected.origin == "received" and window.play_button.get_sensitive()
    # Decode the real received Opus into a fakesink, with no audio device access.
    window.player.shutdown()
    window.player = Player()
    window._connect_player()
    sink = Gst.ElementFactory.make("fakesink", None)
    sink.set_property("sync", True)
    window.player._pipeline.set_property("audio-sink", sink)
    window.play_button.emit("clicked")
    until(lambda: window.player.playing and window.player.position > 0)
    assert window.player.duration == 2040000
    other = Adw.ApplicationWindow(application=app)
    other.player = type(window.player)()
    app.watch_player(other.player)
    sink = Gst.ElementFactory.make("fakesink", None)
    sink.set_property("sync", True)
    other.player._pipeline.set_property("audio-sink", sink)
    other.player.load(window.selected.audio_file.as_uri(), window.selected.duration_ms)
    other.player.play()
    until(lambda: other.player.playing and not window.player.playing)
    window.play_button.emit("clicked")
    until(lambda: window.player.playing and not other.player.playing)
    other.player.shutdown()
    other.close()
    window.rows.select_row(None)
    assert window.meeting_page is None and not window.player.playing
    assert window.detail_stack.get_visible_child_name() == "empty"
    assert window.empty_selection_label.get_label() == text("meeting.emptySelection")
    window.rows.select_row(received)
    assert window.meeting_page is not None and not window.player.playing
    window.play_button.emit("clicked")
    until(lambda: window.player.playing)
    # #8's load() can reject synchronously; the Library must honour that error.
    find = Gst.ElementFactory.find
    Gst.ElementFactory.find = lambda name: None if name == "opusdec" else find(name)
    try:
        window._loaded_key = None
        window.play_button.emit("clicked")
        assert not window.player.playing, "A rejected load must not play the previous URI"
        assert not window.play_button.get_sensitive()
    finally:
        Gst.ElementFactory.find = find
    value = json.loads((window.selected.directory / "meeting.json").read_text())
    value["title"] = "Received title changed after playback error"
    (window.selected.directory / "meeting.json").write_text(json.dumps(value))
    until(lambda: window.selected.title == value["title"])
    assert not window.play_button.get_sensitive(), "A monitor refresh must preserve playback failure state"
    received = next(w for w in walk(window.rows) if hasattr(w, "meeting") and w.meeting.origin == "received")
    window.rows.select_row(window.rows.get_row_at_index(1))
    window.rows.select_row(received)
    window.play_button.emit("clicked")
    until(lambda: window.player.playing and window.player.position > 0)
    audio_path = window.selected.audio_file
    original_audio = audio_path.read_bytes()
    audio_path.unlink()
    until(lambda: not window.selected.has_audio)
    assert not window.player.playing and not window.play_button.get_sensitive()
    audio_path.write_bytes(original_audio)
    until(lambda: window.selected.has_audio)
    kept_key = window.selected.key
    window.close()
    assert not window.player.playing
    # D-1274: reopening from the menu/indicator while the process stays shows
    # the Library and the open meeting at once, never the loading spinner.
    first_sight = []

    def reopened_drawn():
        reopened = next((w for w in app.get_windows() if isinstance(w, LibraryWindow) and w is not window), None)
        if reopened is not None and not first_sight:
            first_sight.append(
                (
                    reopened.drawn_from_warm,
                    reopened.root_box.get_visible_child_name(),
                    reopened.selected.key if reopened.selected else None,
                    reopened.meeting_page.meeting.key if reopened.meeting_page else None,
                )
            )
        return reopened

    app.activate()
    until(lambda: reopened_drawn() is not None)
    reopened = reopened_drawn()
    assert first_sight == [(True, "library", kept_key, kept_key)], first_sight
    assert reopened.loading.get_spinning() is False
    until(lambda: not reopened._pending)
    assert reopened.root_box.get_visible_child_name() == "library"
    assert reopened.selected.key == kept_key and len(reopened.snapshot.meetings) == 9
    reopened.close()
    os.environ["ZIRMETO_LIBRARY_DIR"] = str(fixtures / "received-only/root")
    os.environ["ZIRMETO_SCREENSHOT_ACTIVITY"] = str(fixtures / "received-only/activity.json")
    app.activate()
    single = next(w for w in app.get_windows() if isinstance(w, LibraryWindow))
    until(lambda: not single._pending)
    sink = Gst.ElementFactory.make("fakesink", None)
    sink.set_property("sync", True)
    single.player._pipeline.set_property("audio-sink", sink)
    single.play_button.emit("clicked")
    until(lambda: single.player.playing)
    shutil.rmtree(single.selected.directory)
    until(lambda: single.root_box.get_visible_child_name() == "empty")
    assert not single.player.playing and single._preview_key is None
    single.close()
    offline_root = Path(tmp) / "mounted-library"
    offline_root.mkdir()
    source = next((fixtures / "main/root").glob("Received-*"))
    shutil.copytree(source, offline_root / source.name)
    link = Path(tmp) / "library-link"
    link.symlink_to(offline_root, target_is_directory=True)
    os.environ["ZIRMETO_LIBRARY_DIR"] = str(link)
    app.activate()
    offline = next(w for w in app.get_windows() if isinstance(w, LibraryWindow))
    until(lambda: not offline._pending)
    sink = Gst.ElementFactory.make("fakesink", None)
    sink.set_property("sync", True)
    offline.player._pipeline.set_property("audio-sink", sink)
    offline.play_button.emit("clicked")
    until(lambda: offline.player.playing)
    offline_root.rename(offline_root.with_name("disconnected-library"))
    until(lambda: offline.root_box.get_visible_child_name() == "offline")
    assert not offline.player.playing and offline._preview_key is None
    offline.close()
    os.environ["ZIRMETO_LIBRARY_DIR"] = str(fixtures / "empty/root")
    os.environ["ZIRMETO_SCREENSHOT_ACTIVITY"] = str(fixtures / "empty/activity.json")
    app.activate()
    empty = next(w for w in app.get_windows() if isinstance(w, LibraryWindow))
    until(lambda: not empty._pending)
    assert empty.root_box.get_visible_child_name() == "empty"
    labels = [w.get_label() for w in walk(empty) if isinstance(w, Gtk.Label)]
    assert text("firstRun.hero.title") in labels and text("firstRun.hero.subtitle.computer") in labels
    # D105 §4: no how-to line on desktop; the shortcut is key chips beside Record.
    assert text("firstRun.howTo") not in labels and text("firstRun.hero.subtitle") not in labels
    keys = [w.get_label() for w in walk(empty.hero_shortcut) if "hero-keycap" in w.get_css_classes()]
    assert keys == text("common.shortcut.record").split("+") == ["Ctrl", "R"], keys
    assert empty.hero_shortcut.get_parent() is empty.hero_record.get_parent()
    assert empty.hero_shortcut.get_prev_sibling() is empty.hero_record
    # D-1162: "Ctrl+R starts a recording", said once; the anywhere shortcut lives in Preferences.
    shortcut_words = [w.get_label() for w in walk(empty.hero_shortcut) if isinstance(w, Gtk.Label)]
    assert shortcut_words[-1].strip() == "starts a recording", shortcut_words
    # D-1162: a narrow window wraps the headline instead of cutting it.
    assert empty.hero_title.get_wrap() and empty.hero_title.get_ellipsize() == Pango.EllipsizeMode.NONE
    # D105 §4: "Transcribed on this computer, kept in {folder}", no full stop, the folder a link.
    from zirmeto.library_location import folder_caption

    privacy = text("firstRun.privacy.computer", folder=folder_caption(fixtures / "empty/root"))
    assert empty.privacy_line.get_text() == privacy and not privacy.endswith("."), empty.privacy_line.get_text()
    assert text("privacy.onDevice.computer") not in labels
    opened = []
    real_open = type(empty)._open_library_folder
    type(empty)._open_library_folder = lambda self: opened.append(self) or True
    try:
        assert 'title="' + text("firstRun.openFolder.tooltip") + '"' in empty.privacy_line.get_label()
        assert empty.privacy_line.emit("activate-link", "zirmeto:library-folder")
    finally:
        type(empty)._open_library_folder = real_open
    assert opened == [empty], "the folder link opens the Library folder in Files"
    change = empty.change_folder
    assert change.get_tooltip_text() == text("firstRun.changeFolder.tooltip")
    assert change.get_visible() == (not app.in_flatpak)
    assert change.get_parent().get_first_child() is empty.privacy_line
    chosen = []
    real_choose = type(app).choose_library_folder
    type(app).choose_library_folder = lambda self, parent=None: chosen.append(parent)
    try:
        change.emit("clicked")
    finally:
        type(app).choose_library_folder = real_choose
    assert chosen == [None], "the pencil opens Preferences › Library's Move… flow"
    assert text("firstRun.body") not in labels and text("firstRun.footer") not in labels
    assert (
        text("firstRun.title") not in labels
        and text("firstRun.shortcutHint", shortcut=text("common.shortcut.record")) not in labels
    )
    assert empty.privacy_footer.get_visible()
    # L-27: no header Record, no visible header title, only a hidden accessible "Library" heading.
    empty_view = empty.root_box.get_child_by_name("empty")
    headers = [w for w in walk(empty_view) if isinstance(w, Adw.HeaderBar)]
    assert len(headers) == 1
    header_buttons = [w for w in walk(headers[0]) if isinstance(w, Gtk.Button) and w.get_action_name() == "app.record"]
    assert header_buttons == [], "first-run header must not carry Record"
    assert not any(isinstance(w, Gtk.Label) and w.get_label() == text("app.name") for w in walk(headers[0]))
    assert empty.first_run_heading.get_label() == text("library.title")
    assert empty.first_run_heading.get_accessible_role() == Gtk.AccessibleRole.HEADING
    assert empty.first_run_heading.get_visible() and empty.first_run_heading.get_opacity() == 0.0
    # D105 §4: the mark and the grey waveform on one row; the big Record pill on its own row.
    from zirmeto.brand_mark import ABOUT_MARK_ICON_NAME, BrandMark
    from zirmeto.first_run_hero import HeroWave

    mark_row = empty.hero_wave.get_parent()
    assert isinstance(mark_row.get_first_child(), BrandMark) and isinstance(empty.hero_wave, HeroWave)
    assert mark_row.get_first_child().get_next_sibling() is empty.hero_wave
    record = empty.hero_record
    assert record.get_action_name() == "app.record" and "big-record" in record.get_css_classes()
    marks = [w for w in walk(empty_view) if isinstance(w, BrandMark)]
    assert len(marks) == 1 and marks[0].get_icon_name() == ABOUT_MARK_ICON_NAME and marks[0].get_pixel_size() == 40
    assert empty.hero_title.get_label() == text("firstRun.hero.title")
    assert "hero-subtitle" in empty.hero_subtitle.get_css_classes()
    # D-972: the 720 px column is a cap, not a minimum. A 640 px window stays 640 px wide
    # and keeps the header menu, Close and the hero Record pill on screen.
    empty.set_default_size(640, 720)
    minimum = empty.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
    assert minimum <= 640, f"first-run window needs {minimum} px; it must fit 640 px"
    # get_width() excludes the window frame, so it reads slightly under the requested 640.
    until(lambda: 0 < empty.get_width() <= 640)
    menu = next(w for w in walk(headers[0]) if isinstance(w, Gtk.MenuButton))
    controls = [w for w in walk(headers[0]) if isinstance(w, Gtk.WindowControls) and not w.get_empty()]
    close = next(w for c in controls for w in walk(c) if isinstance(w, Gtk.Button) and "close" in w.get_css_classes())
    for widget, name in ((menu, "menu"), (close, "Close"), (record, "Record pill"), (empty.hero_wave, "wave")):
        ok, bounds = widget.compute_bounds(empty)
        assert ok and widget.get_mapped(), name
        assert bounds.get_x() >= 0 and bounds.get_x() + bounds.get_width() <= empty.get_width(), (name, bounds.get_x())
    empty.set_default_size(1120, 720)
    until(lambda: empty.get_width() > 1000)
    clamp = next(w for w in walk(empty_view) if isinstance(w, Adw.Clamp))
    until(lambda: clamp.get_child().get_width() == 860)  # wide windows keep the 860 px column (as drawn)
    # One left edge (D105 §4): mark, hero, Record and the privacy line all start at the column's x.
    column = clamp.get_child().compute_bounds(empty)[1].get_x()
    for widget in (marks[0], empty.hero_title, empty.hero_subtitle, record, empty.privacy_footer):
        ok, bounds = widget.compute_bounds(empty)
        assert ok and round(bounds.get_x()) == round(column), (widget, bounds.get_x(), column)
    # A sandbox fallback is the initial Library too: the line names that folder,
    # never Music/Zirmeto. Settings/Show in Files use the actual primary path.
    from zirmeto import library_location

    fallback = Path(tmp) / "private-data/zirmeto/Library"
    with (
        patch.dict(os.environ),
        patch.object(library_location, "initial_root", return_value=fallback),
        patch.object(library_location, "primary", return_value=fallback),
    ):
        os.environ.pop("ZIRMETO_LIBRARY_DIR", None)
        empty._updated(empty.snapshot)
        assert empty.privacy_line.get_text() == text("firstRun.privacy.computer", folder=folder_caption(fallback))
    empty._updated(empty.snapshot)
    assert empty.privacy_footer.get_visible() and empty.privacy_line.get_text() == privacy
    app.on_about()
    until(lambda: isinstance(empty.get_visible_dialog(), Adw.AboutDialog))
    about = empty.get_visible_dialog()
    assert about.get_application_name() == "Zirmeto"
    assert about.get_application_icon() == "pinecone-symbolic"
    # L-65 (D103 §6): one line saying what the app does, zirmeto.talk, and no format link.
    assert about.get_comments() == text("about.tagline.computer")
    assert about.get_website() == "https://zirmeto.talk" and not about.get_support_url()
    assert about.get_issue_url() == "https://github.com/codemyriad/cassini-gnome/issues"
    about.close()
    until(lambda: empty.get_visible_dialog() is None)
    app.activate_action("record", None)
    assert app.record_first is not None and app.recorder is None, "Opening Record must not start devices"
    app.record_first.close()
    empty.close()
print("Library GUI passed: fixtures, selection, singleton, menu, first-run and Record routing")
