#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""D116 (D-1292) marked moments: Mark a moment while recording, Mark this moment on the player bar,
the turn menu and Ctrl+Shift+M, the card above the transcript (seek, collapse, remove) and the
Library row count. Writes the light or dark board to CASSINI_SCREENSHOT_OUT."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

if os.environ.get("CASSINI_SCREENSHOT_ISOLATED") != "1" or os.environ.get("WAYLAND_DISPLAY"):
    raise SystemExit("Use build-aux/ux-screenshot.sh")
if "--gtk-child" not in sys.argv:
    result = subprocess.run([sys.executable, __file__, "--gtk-child"], capture_output=True, text=True, timeout=120)
    print(result.stdout, end="")
    print(result.stderr, file=sys.stderr, end="")
    raise SystemExit(result.returncode or bool(re.search(r"Gtk-(WARNING|CRITICAL)", result.stderr)))

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")
from dispatch_wait import dispatch_until  # noqa: E402
from gi.repository import Gio, Gtk  # noqa: E402
from painted import apply_screenshot_scheme, painted_node  # noqa: E402

Gio.resources_register(Gio.Resource.load(str(Path(os.environ["CASSINI_TEST_BUILD"]) / "src/cassini-talk.gresource")))
from cassini_talk import moments  # noqa: E402
from cassini_talk.main import CassiniApplication  # noqa: E402
from cassini_talk.meeting_store import read_metadata  # noqa: E402
from cassini_talk.moments_card import MomentsCard  # noqa: E402
from cassini_talk.strings import plural, text  # noqa: E402


def until(check, message="Marked moments UI condition timed out"):
    dispatch_until(check, message)


def widgets(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from widgets(child)
        child = child.get_next_sibling()


def stored(directory):
    return read_metadata(directory).get("moments", [])


def row_for(window, key):
    return next(
        w
        for w in widgets(window.rows)
        if isinstance(w, Gtk.ListBoxRow) and getattr(getattr(w, "meeting", None), "key", None) == key
    )


def row_count(window, key):
    found = [w for w in widgets(row_for(window, key)) if w.has_css_class("row-moments")]
    return found[0] if found else None


with tempfile.TemporaryDirectory() as temporary:
    root = Path(temporary)
    subprocess.run([sys.executable, str(ROOT / "ux/library-vectors/make.py"), str(root / "fixtures")], check=True)
    schemas = root / "schemas"
    schemas.mkdir()
    shutil.copyfile(
        ROOT / "data/io.codemyriad.CassiniTalk.gschema.xml", schemas / "io.codemyriad.CassiniTalk.gschema.xml"
    )
    subprocess.run(["glib-compile-schemas", str(schemas)], check=True)
    os.environ.update(
        GSETTINGS_SCHEMA_DIR=str(schemas),
        CASSINI_LIBRARY_DIR=str(root / "fixtures/main/root"),
        CASSINI_SCREENSHOT_ACTIVITY=str(root / "fixtures/main/activity.json"),
        CASSINI_SCREENSHOT_NOW="1793107080000",
    )
    Gtk.Settings.get_default().props.gtk_enable_animations = False
    apply_screenshot_scheme()
    app = CassiniApplication("com.gocassini.MomentsTest", "test", "development")
    app.register(None)
    app.activate()
    window = app.get_active_window()
    window.set_default_size(1130, 730)
    until(lambda: not window._pending, "library did not settle")

    # 1) Recording: Mark a moment sits after Stop and marks the recording position.
    live = next(m for m in window.snapshot.meetings if m.lifecycle == "recording")
    window.open_meeting(live)
    page = window.recording_page
    assert page is not None and page.mark_button.get_parent() is page.stop.get_parent()
    assert page.mark_button.get_sensitive()
    elapsed = page.elapsed()
    page.mark_button.emit("clicked")
    until(lambda: len(stored(live.directory)) == 1, "Mark a moment wrote nothing while recording")
    (marked,) = stored(live.directory)
    assert set(marked) == {"id", "atMs"} and abs(marked["atMs"] - elapsed) < 5000, (marked, elapsed)
    # Ctrl+Shift+M (win.mark-moment) marks there too; within 1 s it is skipped.
    window.activate_action("win.mark-moment", None)
    until(lambda: page._marking == 0)
    assert len(stored(live.directory)) == 1, "the 1 s dedupe rule did not hold"
    # Not while editing text (HARMONY §8).
    page.title_entry.grab_focus()
    until(lambda: window._text_focused())
    assert window.mark_moment() is False

    # 2) A saved meeting: the bar's last control, the turn menu and the card.
    chosen = next(m for m in window.snapshot.meetings if m.lifecycle == "saved" and m.words and m.has_audio)
    window.rows.select_row(row_for(window, chosen.key))
    until(lambda: window.meeting_page is not None and window.meeting_page.meeting.key == chosen.key)
    meeting_page = window.meeting_page
    until(lambda: meeting_page.mark_button.get_mapped(), "Mark this moment is not on the player bar")
    bar = meeting_page.mark_button.get_parent()
    assert bar.get_last_child() is meeting_page.mark_button, "Mark this moment is not the bar's right-most control"
    assert meeting_page.mark_button.get_tooltip_text() == text("moments.markThisMoment")
    assert not meeting_page.moments_card.get_visible(), "the card shows with no moments"
    assert row_count(window, chosen.key) is None, "a row with no moments shows a count"

    meeting_page.mark_button.emit("clicked")
    until(lambda: meeting_page.moments_card.get_visible() and len(meeting_page.moments_card.rows) == 1)
    assert stored(chosen.directory)[0]["atMs"] == meeting_page.playhead_ms()

    # The turn menu marks the turn's first word, whatever the playhead.
    turns = [t for t in meeting_page._turns if t.start_ms >= 1000 and t.words]
    turn = turns[0]
    until(lambda: turn.index in meeting_page.bound or meeting_page.bound, "no transcript rows were built")
    row = meeting_page.bound.get(turn.index, next(iter(meeting_page.bound.values())))[2]
    turn = row._turn
    popover = meeting_page._open_turn_menu(row, turn, 30, 10)
    until(lambda: popover.get_mapped(), "the turn menu did not open")
    item = next(
        w
        for w in widgets(popover)
        if w.__gtype__.name == "GtkModelButton" and text("moments.markThisMoment") in w.get_property("text")
    )
    until(lambda: item.get_mapped() and item.get_width() > 0)
    assert item.activate()
    expected = sorted({0, turn.start_ms} if turn.start_ms >= 1000 else {0})
    until(lambda: [m["atMs"] for m in stored(chosen.directory)] == expected, "the turn menu did not mark")
    card = meeting_page.moments_card
    until(lambda: len(card.rows) == len(expected) and card.index_ready, "the card rows or previews did not appear")
    assert card.heading.get_label() == plural("moments.card.heading", len(expected), count=len(expected))
    assert [r._moment["atMs"] for r in card.rows] == expected, "the card is not in time order"
    first = card.rows[-1]
    assert first._seek.get_child().get_first_child().get_label() == meeting_page._clock(expected[-1])
    speaker = chosen.speaker_for(turn.speaker).name
    assert first._preview.get_label().startswith(speaker), first._preview.get_label()

    # Library row: plain grey bookmark and number.
    until(lambda: row_count(window, chosen.key) is not None, "the Library row shows no count")
    count = row_count(window, chosen.key)
    assert [w.get_label() for w in widgets(count) if isinstance(w, Gtk.Label)] == [str(len(expected))]
    assert not count.has_css_class("badge")

    # Collapse and expand.
    card.toggle.set_active(False)
    assert not card.revealer.get_reveal_child()
    card.toggle.set_active(True)
    until(lambda: card.revealer.get_child_revealed())

    window.set_default_size(1120, 720)
    ticks = []
    window.add_tick_callback(lambda *_, ticks=ticks: (ticks.append(True), len(ticks) < 4)[1])
    window.queue_draw()
    until(lambda: len(ticks) >= 4, "frame ticks did not advance")
    node = painted_node(window)
    texture = window.get_renderer().render_texture(node, node.get_bounds())
    assert texture.save_to_png(os.environ["CASSINI_SCREENSHOT_OUT"])

    # Remove keys by id; the last one hides the card and the row count.
    for _ in range(len(expected)):
        before = len(stored(chosen.directory))
        card.rows[0]._remove.emit("clicked")
        until(lambda before=before: len(stored(chosen.directory)) == before - 1, "remove did not write")
        until(lambda before=before: len(card.rows) == before - 1 or not card.get_visible(), "the card kept the row")
    until(lambda: not card.get_visible(), "the card stays with no moments")
    until(lambda: row_count(window, chosen.key) is None, "the row count stays with no moments")
    assert moments.count(read_metadata(chosen.directory)) == 0
    assert json.loads((chosen.directory / "meeting.json").read_text())["moments"] == []

    # 3) BUG-CLASSES #1/#2: an 11-hour transcript with thousands of moments. The main thread builds
    # rows only for what is on screen (none while collapsed), and the preview index on a worker.
    count_words = 100_000
    words = tuple(
        SimpleNamespace(speaker=f"s{(i // 7) % 3}", start_ms=i * 400, text=f"w{i}") for i in range(count_words)
    )
    big = SimpleNamespace(
        metadata={},
        words=words,
        speakers=(),
        duration_ms=count_words * 400,
        speaker_for=lambda identifier: SimpleNamespace(name=identifier),
    )
    removed = []

    def scaled(count):
        """Main-thread CPU seconds to open a card of `count` moments, then to remove one while collapsed."""
        step = count_words * 400 // count
        items = [{"id": f"m{i}", "atMs": i * step} for i in range(count)]
        big_card = MomentsCard(on_seek=lambda _ms: None, on_remove=lambda *a: removed.append(a), clock=str)
        host = Gtk.Window(child=big_card, default_width=720, transient_for=window)
        host.present()
        until(lambda: host.get_mapped(), "the scaling card did not map")
        started = time.thread_time()
        big_card.update(big, items)
        until(lambda: big_card.index_ready and big_card.rows, "the scaling card built no rows")
        until(lambda: big_card.rows[0]._preview.get_label().startswith("s0 · w0"), "rows show no preview")
        opened = time.thread_time() - started
        built = len(big_card.rows)
        big_card.toggle.set_active(False)
        until(lambda: not big_card.revealer.get_child_revealed())
        started = time.thread_time()
        big_card.update(big, items[: count // 2] + items[count // 2 + 1 :])
        until(lambda: len(big_card.items) == count - 1)
        removal = time.thread_time() - started
        assert big_card.heading.get_label() == plural("moments.card.heading", count - 1, count=count - 1)
        host.destroy()
        return opened, removal, built

    opened, removal, built = scaled(5_000)
    opened2, removal2, built2 = scaled(10_000)
    # GTK keeps a fixed window of rows around the viewport (about 200), whatever the list length.
    assert 0 < built2 <= built < 400, f"rows built: {built} for 5k, {built2} for 10k moments (not virtualized)"
    assert opened2 < 0.5 and removal2 < 0.2, f"10k moments: open {opened2:.3f}s, collapsed removal {removal2:.3f}s"
    assert opened2 < 2.5 * opened + 0.05, f"open is not linear: {opened:.3f}s → {opened2:.3f}s"
    assert removal2 < 2.5 * removal + 0.05, f"removal is not linear: {removal:.3f}s → {removal2:.3f}s"
    print(
        f"moments scaling: {built}/{built2} rows, open {opened:.3f}/{opened2:.3f}s, collapsed removal {removal:.3f}/{removal2:.3f}s"
    )

    window._fixture_activity = window._activity = {}
    window.monitor.capture_activity = lambda: {}
    window.close()
    app.comfort.close()

print("PASS Marked moments: recording, player bar, turn menu, shortcut, card, row count and remove")
