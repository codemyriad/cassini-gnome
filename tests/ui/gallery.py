#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1157 QA gallery: one main screen of the real app, in one scheme, size and text size.

Not a test. build-aux/ux-gallery.sh runs this once per screen, scheme, window
size and text size, against the shared Library fixtures, and names the files
gnome-NN-screen[-narrow|-large-text]-light|dark.png. The window is grabbed from
the private Xvfb root so menus (their own surfaces) are in the picture; Xvfb
has no compositor, so there is no shadow and no rounded corner to trim.

Environment: CASSINI_GALLERY_SCREEN (a key of SCREENS), CASSINI_GALLERY_SIZE
(wide or narrow), CASSINI_GALLERY_LARGE_TEXT=1 (GNOME Large Text, scale 1.25),
CASSINI_SCREENSHOT_SCHEME=dark, CASSINI_SCREENSHOT_OUT (any file in the output
folder).
"""

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if os.environ.get("CASSINI_SCREENSHOT_ISOLATED") != "1" or os.environ.get("WAYLAND_DISPLAY"):
    raise SystemExit("Use build-aux/ux-screenshot.sh")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")
gi.require_version("GdkX11", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, GdkX11, Gio, GLib, Graphene, Gst, Gtk  # noqa: E402

Gio.resources_register(Gio.Resource.load(str(Path(os.environ["CASSINI_TEST_BUILD"]) / "src/cassini-talk.gresource")))
from cassini_talk.main import CassiniApplication  # noqa: E402

SIZES = {"wide": (1130, 730), "narrow": (370, 790)}
NOW = "1793107080000"
SCREEN = os.environ["CASSINI_GALLERY_SCREEN"]
SIZE = os.environ.get("CASSINI_GALLERY_SIZE", "wide")
LARGE = os.environ.get("CASSINI_GALLERY_LARGE_TEXT") == "1"
DARK = os.environ.get("CASSINI_SCREENSHOT_SCHEME") == "dark"
OUT = Path(os.environ["CASSINI_SCREENSHOT_OUT"]).parent


def until(check, message="Gallery screen did not settle", seconds=20):
    end = time.monotonic() + seconds
    context = GLib.MainContext.default()
    while time.monotonic() < end:
        for _ in range(64):
            if not context.pending():
                break
            context.iteration(False)
        if check():
            return
        time.sleep(0.005)
    assert check(), message


def idle(seconds):
    end = time.monotonic() + seconds
    until(lambda: time.monotonic() >= end)


def widgets(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from widgets(child)
        child = child.get_next_sibling()


def grab(window):
    """The window's own pixels from the Xvfb root, popovers included."""
    from PIL import ImageGrab

    x11 = ctypes.CDLL("libX11.so.6")
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    x11.XTranslateCoordinates.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int, ctypes.c_int]
    x11.XTranslateCoordinates.argtypes += [ctypes.POINTER(ctypes.c_int)] * 2 + [ctypes.POINTER(ctypes.c_ulong)]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    display = x11.XOpenDisplay(None)
    assert display
    x, y, child = ctypes.c_int(), ctypes.c_int(), ctypes.c_ulong()
    try:
        xid = GdkX11.X11Surface.get_xid(window.get_surface())
        root = x11.XDefaultRootWindow(display)
        assert x11.XTranslateCoordinates(
            display, xid, root, 0, 0, ctypes.byref(x), ctypes.byref(y), ctypes.byref(child)
        )
        dx, dy = window.get_surface_transform()
        left, top = x.value + int(dx), y.value + int(dy)
        box = (left, top, left + window.get_width(), top + window.get_height())
        return ImageGrab.grab(bbox=box, xdisplay=os.environ["DISPLAY"])
    finally:
        x11.XCloseDisplay(display)


def name(stem):
    variant = "-narrow" if SIZE == "narrow" else ""
    variant += "-large-text" if LARGE else ""
    return f"gnome-{stem}{variant}-{'dark' if DARK else 'light'}.png"


SHOTS = []


def shoot(window, stem, settle=0.6):
    """Let animations, idle loads and the paint finish, then save the window."""
    idle(settle)
    # D-1162: repaint every pixel before the grab. Under Xvfb's software GL a fragment of the screen
    # shown before could survive the partial redraw: the "stray dot" after the last speaker in the
    # Imported recording shot was the underline of the previous meeting's "Speaker 3". A frame
    # with the window's content hidden makes the next frame a full repaint.
    content = window.get_child()
    content.set_opacity(0.0)
    hidden = []
    window.add_tick_callback(lambda *_: (hidden.append(True), len(hidden) < 2)[1])
    until(lambda: len(hidden) >= 2)
    content.set_opacity(1.0)
    ticks = []
    window.add_tick_callback(lambda *_: (ticks.append(True), len(ticks) < 4)[1])
    window.queue_draw()
    until(lambda: len(ticks) >= 4)
    image = grab(window)
    target = OUT / name(stem)
    image.save(target)
    SHOTS.append(dict(file=target.name, width=image.width, height=image.height))
    print(f"Saved {target}", flush=True)


def scrolled_pages(widget):
    """Vertical scrollers in view whose content is taller than their viewport."""
    for child in widgets(widget):
        if isinstance(child, Gtk.ScrolledWindow) and child.get_mapped():
            adjustment = child.get_vadjustment()
            if adjustment.get_upper() - adjustment.get_page_size() > 8:
                yield adjustment


def shoot_with_scroll(window, stem, container):
    """A tall page: its top, then its end, so every row of it is seen."""
    shoot(window, stem)
    adjustments = list(scrolled_pages(container))
    if adjustments:
        for adjustment in adjustments:
            adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
        shoot(window, stem + "-end")


def quiet_player(window):
    """Fixture audio plays into a fakesink, never into the host."""
    from cassini_talk.folder_player import FolderPlayer

    window.player.shutdown()
    sink = Gst.ElementFactory.make("fakesink", None)
    sink.set_property("sync", True)
    window.player = FolderPlayer(audio_sink=sink)
    window._connect_player()


def meeting(window, title=None, *, test=None):
    found = [m for m in window.snapshot.meetings if (m.title == title if title else test(m))]
    assert len(found) == 1, [m.title for m in window.snapshot.meetings]
    return found[0]


def open_meeting(window, title=None, *, test=None, seek=None):
    chosen = meeting(window, title, test=test)
    window.open_meeting(chosen)
    if seek is not None:
        window.player.seek(seek)
    until(lambda: window.meeting_page is not None and window.meeting_page.list.ready)
    return chosen


def models_on(app):
    """Render the accepted On state of the optional models, as the boards do."""
    if app.diarization_models:
        until(
            lambda: (
                not app.diarization_models.snapshot()["busy"]
                and not (app.voice_models and app.voice_models.snapshot()["busy"])
            )
        )
        app.diarization_models._change(downloaded=True, ready=True, busy=False, percent=100)
        if app.voice_models:
            app.voice_models._change(downloaded=True, ready=True, busy=False, percent=100)


def seed_voices(app, window):
    from cassini_talk.voice_board import seed

    chosen = meeting(window, "Client call, Rossi & Partners")
    window.monitor._executor.submit(seed, app, chosen).result(timeout=5)


def open_menu(window, button):
    button.popup()
    popover = button.get_popover()
    until(popover.get_mapped)
    return popover


def library(app, window):
    shoot(window, "01-library")


def meeting_screen(app, window):
    open_meeting(window, "Budget review", seek=192000)
    shoot(window, "02-meeting")


def search(app, window):
    window.toggle_search()
    window.search_page.entry.set_text("budget")
    window.search_page.choose_speaker("Marta")
    until(lambda: not window.search_page.pending and len(window.search_page.hits) == 4)
    if SIZE == "narrow":
        # Choosing a place there opens it over the list; show the list itself.
        shoot(window, "03-search")
        return
    index = next(i for i, hit in enumerate(window.search_page.hits) if hit.position_ms == 872000)
    window.search_page.selection.set_selected(index)
    shoot(window, "03-search")


def live_recording(app, window):
    from cassini_talk.recording_details import recording_observation

    chosen = meeting(window, test=lambda m: m.lifecycle == "recording")
    observed = window.monitor._executor.submit(recording_observation, chosen, freshness_seconds=None).result(timeout=5)
    app.comfort.states[chosen.key] = dict(observed, silent=observed["levels"][0] == 0, line=None)
    window.open_meeting(chosen)
    window._update_live()
    return chosen


def recording(app, window):
    live_recording(app, window)
    shoot(window, "04-recording")


def recording_live(app, window):
    """D-1283: the recording view with lines written down while recording."""
    from cassini_talk.live_transcript import LiveSegment

    chosen = live_recording(app, window)
    queue = app._ensure_transcriber()
    lines = (
        (4000, "microphone", "Thanks for joining. Shall we start with the migration plan?"),
        (11000, "system", "Yes. The database copy finished last night, so we can switch over on Thursday."),
        (19500, "microphone", "Great. Who is telling the support team?"),
    )
    for index, (ms, track, words) in enumerate(lines):
        queue.live.add([chosen.directory], LiveSegment(ms, track, f"{index:064x}:16000", track, words))
    window.recording_page.refresh_live()
    until(lambda: window.recording_page.live_transcript.get_mapped())
    shoot(window, "04b-recording-live")


def transcribing(app, window):
    open_meeting(window, "Client call, Rossi & Partners")
    shoot(window, "05-transcribing")


def speakers(app, window):
    seed_voices(app, window)
    open_meeting(window, "Client call, Rossi & Partners")
    window.meeting_page.name_speakers("guest")
    dialog = window.meeting_page.speakers_dialog
    dialog.entry.set_text("Giulia")
    until(lambda: dialog.voices_loaded)
    shoot(window, "06-name-the-speakers")


PREFERENCE_PAGES = (("recording", "recording"), ("transcription", "transcription"), ("library", "library"))
PREFERENCE_PAGES += (("browserCompanion", "companion"),)


def preferences(app, window):
    seed_voices(app, window)
    models_on(app)
    app.on_preferences()
    dialog = app.settings_dialog
    until(lambda: dialog._future is None and dialog.library_stats is not None)
    for page, stem in PREFERENCE_PAGES:
        dialog.set_visible_page_name(page)
        until(lambda: dialog._future is None)
        shoot_with_scroll(window, f"07-preferences-{stem}", dialog.pages[page])


def saved_voices(app, window):
    seed_voices(app, window)
    models_on(app)
    app.on_preferences()
    dialog = app.settings_dialog
    dialog.set_visible_page_name("transcription")
    dialog._show_voices()
    until(lambda: not dialog.saved_voices_page._loading and dialog._future is None)
    shoot_with_scroll(window, "08-saved-voices", dialog)


def recently_deleted(app, window):
    controller = app.meeting_trash
    for title in ("Planning, Q4", "Design crit"):
        controller.request(meeting(window, title), window)
        until(lambda: not controller.operations)
        if controller.toast:
            controller.toast.dismiss()
    until(lambda: not controller.operations and not window._pending)
    dialog = app.on_trash()
    until(lambda: len(dialog.rows) == 2)
    shoot(window, "09-recently-deleted")


def export(app, window):
    open_meeting(window, "Budget review")
    window.show_export()
    shoot(window, "10-export")


def received(app, window):
    open_meeting(window, test=lambda m: m.directory.name.startswith("Received-"), seek=2000)
    shoot(window, "11-received")


def date_hover(app, window):
    """D-1177: the pointer on "Date unknown" in the Imported recording's header."""
    open_meeting(window, test=lambda m: m.directory.name.startswith("Received-"), seek=2000)
    button = window.meeting_page.date_button
    until(lambda: button.get_mapped() and button.get_width() > 0)
    ok, point = button.compute_point(window, Graphene.Point().init(button.get_width() / 2, button.get_height() / 2))
    assert ok
    x, y = point.x, point.y
    xid = GdkX11.X11Surface.get_xid(window.get_surface())
    window.get_display().sync()
    subprocess.run(["xdotool", "mousemove", "--sync", "--window", str(xid), str(int(x)), str(int(y))], check=True)
    until(lambda: button.get_state_flags() & Gtk.StateFlags.PRELIGHT)
    shoot(window, "24-date-hover")


def first_run(app, window):
    shoot(window, "12-first-run")


def what_is_recorded(app, window):
    live_recording(app, window)
    window.recording_page.change_sources.emit("clicked")
    shoot(window, "12-what-is-recorded")


def meeting_menu(app, window):
    open_meeting(window, "Budget review")
    menu = window.meeting_page.more_menu
    button = next(
        w for w in widgets(window.meeting_page) if isinstance(w, Gtk.MenuButton) and w.get_menu_model() == menu
    )
    open_menu(window, button)
    shoot(window, "14-meeting-menu")


def main_menu(app, window):
    button = next(
        w
        for w in widgets(window)
        if isinstance(w, Gtk.MenuButton) and w.get_mapped() and w.get_menu_model() and w.get_primary()
    )
    open_menu(window, button)
    shoot(window, "15-main-menu")


def library_row_menu(app, window):
    chosen = meeting(window, "Budget review")
    row = next(w for w in widgets(window.rows) if getattr(w, "meeting", None) == chosen)
    popover = window._row_menu(row, 170, 20)
    until(popover.get_mapped)
    shoot(window, "16-library-row-menu")


def recording_details(app, window):
    open_meeting(window, "Budget review")
    window.show_recording_details()
    shoot(window, "17-recording-details")


def keyboard_shortcuts(app, window):
    app.on_shortcuts()
    shoot(window, "18-keyboard-shortcuts")


def help_screen(app, window):
    app.on_help()
    shoot(window, "19-help")


def about(app, window):
    app.on_about()
    shoot(window, "20-about")


def activate_menu_item(popover, label):
    def labels(widget):
        return [w.get_text() for w in widgets(widget) if isinstance(w, Gtk.Label)]

    items = [w for w in widgets(popover) if w.__gtype__.name == "GtkModelButton" and label in labels(w)]
    assert len(items) == 1, label
    assert items[0].activate()


def rename(app, window):
    """Rename through the meeting menu, as a person does."""
    from cassini_talk.strings import text

    open_meeting(window, "Budget review")
    menu = window.meeting_page.more_menu
    button = next(
        w for w in widgets(window.meeting_page) if isinstance(w, Gtk.MenuButton) and w.get_menu_model() == menu
    )
    activate_menu_item(open_menu(window, button), text("meeting.renameEllipsis"))
    until(lambda: window.rename_dialog is not None, "Meeting menu › Rename… opened no dialog")
    shoot(window, "21-rename")


def set_date_dialog(window):
    """D112: Set date and time… from the meeting menu of the imported meeting with no date."""
    from cassini_talk.strings import text

    chosen = meeting(window, test=lambda m: m.directory.name.startswith("Received-"))
    # Saved at 15:12 UTC the day before and 34 min long: the dialog suggests 34 min earlier, local time.
    day = 86_400_000
    saved = int(NOW) // day * day - day + (15 * 60 + 12) * 60_000
    os.utime(chosen.audio_file, ns=(saved * 1_000_000, saved * 1_000_000))
    open_meeting(window, test=lambda m: m.directory.name.startswith("Received-"))
    assert window.meeting_page.meeting.started_at_ms is None
    menu = window.meeting_page.more_menu
    button = next(
        w for w in widgets(window.meeting_page) if isinstance(w, Gtk.MenuButton) and w.get_menu_model() == menu
    )
    activate_menu_item(open_menu(window, button), text("meeting.setDateTimeEllipsis"))
    until(lambda: window.set_date_dialog is not None, "Meeting menu › Set date and time… opened no dialog")
    dialog = window.set_date_dialog
    # The fixture's audio file was saved when the fixtures were made: the prefill comes from it.
    until(lambda: dialog.hint.get_visible(), "Set date and time did not prefill from the file")
    return dialog


def set_date(app, window):
    set_date_dialog(window)
    shoot(window, "22-set-date")


def set_date_saved(app, window):
    """After Save the meeting moves to its day and "Date unknown" disappears when it's empty."""
    from cassini_talk.strings import text

    dialog = set_date_dialog(window)
    directory = dialog.meeting.directory
    dialog.calendar.select_day(GLib.DateTime.new_local(2026, 10, 26, 12, 0, 0))
    dialog.hour.set_value(10)
    dialog.minute.set_value(30)
    assert dialog.confirm.get_sensitive()
    dialog.confirm.emit("clicked")
    until(lambda: dialog.closed, "Set date and time did not save")
    until(
        lambda: any(m.directory == directory and m.started_at_user for m in window.snapshot.meetings),
        "The saved date did not reach the Library",
    )
    window.back_to_library()
    until(lambda: window.root_box.get_visible_child_name() == "library")
    titles = [g.title for g in window.snapshot.groups(now_ms=window.now_ms, tz=window.tz)]
    assert text("library.group.unknownDate") not in titles, titles
    shoot(window, "23-set-date-saved")


def background_dialog(window):
    """D112 (2C): Name the speakers on "Budget review", with Dario switched to a background voice."""
    open_meeting(window, "Budget review")
    page = window.meeting_page
    page.name_speakers("guest")
    dialog = page.speakers_dialog
    until(lambda: dialog.voices_loaded and dialog.get_mapped())
    dialog.entry.set_text("Giulia")
    return page, dialog


def speaker_row(app, window):
    _page, dialog = background_dialog(window)
    shoot(window, "24-speaker-row")
    return dialog


def background_voice(app, window):
    _page, dialog = background_dialog(window)
    dialog.select_speaker("dario")
    dialog.background.set_active(True)
    shoot(window, "25-background-voice")


def background_saved(window):
    page, dialog = background_dialog(window)
    dialog.select_speaker("dario")
    dialog.background.set_active(True)
    dialog.save.emit("clicked")
    until(lambda: dialog.closed and page.meeting.background_speakers == {"dario"}, "Save did not apply")
    runs = page._runs()
    index = next(i for i, run in enumerate(runs) if run is not None and run[0] == i)
    page.list.scroll_to(max(0, index - 1), Gtk.ListScrollFlags.NONE, None)
    until(lambda: index in page.bound and page.bound[index][2].get_mapped(), "folded row never shown")
    return page, index


def background_folded(app, window):
    """After Save: the names row keeps the real speakers, the turns fold, and the toast offers Undo."""
    background_saved(window)
    shoot(window, "26-background-folded", settle=0.3)


def background_opened(app, window):
    page, index = background_saved(window)
    page.bound[index][2]._fold.emit("clicked")
    until(lambda: index in page.bound and page.bound[index][2].body.get_visible(), "fold did not open")
    shoot(window, "27-background-opened", settle=0.3)


# screen -> (fixture case, function)
SCREENS = {
    "library": ("main", library),
    "meeting": ("main", meeting_screen),
    "search": ("main", search),
    "recording": ("recording", recording),
    "recording-live": ("recording", recording_live),
    "transcribing": ("main", transcribing),
    "speakers": ("main", speakers),
    "preferences": ("main", preferences),
    "saved-voices": ("main", saved_voices),
    "recently-deleted": ("main", recently_deleted),
    "export": ("main", export),
    "received": ("main", received),
    "first-run": ("empty", first_run),
    "what-is-recorded": ("recording", what_is_recorded),
    "meeting-menu": ("main", meeting_menu),
    "main-menu": ("main", main_menu),
    "library-row-menu": ("main", library_row_menu),
    "recording-details": ("main", recording_details),
    "keyboard-shortcuts": ("main", keyboard_shortcuts),
    "help": ("main", help_screen),
    "about": ("main", about),
    "rename": ("main", rename),
    "set-date": ("main", set_date),
    "set-date-saved": ("main", set_date_saved),
    "date-hover": ("main", date_hover),
    "speaker-row": ("main", speaker_row),
    "background-voice": ("main", background_voice),
    "background-folded": ("main", background_folded),
    "background-opened": ("main", background_opened),
}


def main():
    case, screen = SCREENS[SCREEN]
    with tempfile.TemporaryDirectory() as temporary:
        tmp = Path(temporary)
        schemas = tmp / "schemas"
        schemas.mkdir()
        shutil.copyfile(
            ROOT / "data/io.codemyriad.CassiniTalk.gschema.xml", schemas / "io.codemyriad.CassiniTalk.gschema.xml"
        )
        subprocess.run(["glib-compile-schemas", str(schemas)], check=True)
        fixtures = tmp / "fixtures"
        subprocess.run([sys.executable, str(ROOT / "ux/library-vectors/make.py"), str(fixtures)], check=True)
        subprocess.run([sys.executable, str(ROOT / "tests/ui/recording-fixture.py"), str(fixtures)], check=True)
        # The usual place, so paths on screen read like a person's own (D-1157).
        library_dir = Path.home() / "Music/Cassini"
        library_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(fixtures / case / "root", library_dir)  # keeps the sparse WAVs sparse
        os.environ.update(
            GSETTINGS_SCHEMA_DIR=str(schemas),
            CASSINI_LIBRARY_DIR=str(library_dir),
            CASSINI_SCREENSHOT_ACTIVITY=str(fixtures / case / "activity.json"),
            CASSINI_SCREENSHOT_NOW=NOW,
        )
        settings = Gtk.Settings.get_default()
        settings.props.gtk_enable_animations = False
        settings.props.gtk_cursor_blink = False
        settings.props.gtk_font_name = "Cantarell 11"
        if LARGE:
            # GNOME Large Text is text-scaling-factor 1.25, which GTK reads as Xft DPI.
            settings.props.gtk_xft_dpi = int(96 * 1.25 * 1024)
        Adw.StyleManager.get_default().set_color_scheme(
            Adw.ColorScheme.FORCE_DARK if DARK else Adw.ColorScheme.FORCE_LIGHT
        )
        version = re.search(r"version: '([^']+)'", (ROOT / "meson.build").read_text()).group(1)
        app = CassiniApplication("com.gocassini.GalleryTest", version, "development")
        app.register(None)
        app.activate()
        window = app.get_active_window()
        width, height = SIZES[SIZE]
        window.set_default_size(width, height)
        until(lambda: not window._pending and window.get_width() > 0)
        quiet_player(window)
        screen(app, window)
        (OUT / f"{SCREEN}-{SIZE}{'-large-text' if LARGE else ''}-{'dark' if DARK else 'light'}.json").write_text(
            json.dumps(
                dict(
                    screen=SCREEN,
                    size=SIZE,
                    defaultSize=[width, height],
                    largeText=LARGE,
                    dark=DARK,
                    gtk=[Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version()],
                    adwaita=[Adw.get_major_version(), Adw.get_minor_version(), Adw.get_micro_version()],
                    scale=window.get_scale_factor(),
                    xftDpi=settings.props.gtk_xft_dpi / 1024,
                    shots=SHOTS,
                ),
                indent=2,
            )
            + "\n"
        )
        os._exit(0)  # The capture is done; skip teardown of dialogs and players.


main()
