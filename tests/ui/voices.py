#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Private GTK: enrol/duplicate decisions, failures, Forget and future formats."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if os.environ.get("CASSINI_SCREENSHOT_ISOLATED") != "1" or os.environ.get("WAYLAND_DISPLAY"):
    raise SystemExit("Use build-aux/ux-screenshot.sh")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")
from gi.repository import Adw, Gio, GLib, Gst, Gtk  # noqa: E402

Gio.resources_register(Gio.Resource.load(str(Path(os.environ["CASSINI_TEST_BUILD"]) / "src/cassini-talk.gresource")))
from cassini_talk.main import CassiniApplication  # noqa: E402
from cassini_talk.meeting_store import read_metadata, update_metadata  # noqa: E402
from cassini_talk.settings_dialog import SettingsDialog  # noqa: E402
from cassini_talk.voice_board import seed  # noqa: E402


def until(check):
    deadline = time.monotonic() + 8
    context = GLib.MainContext.default()
    while time.monotonic() < deadline:
        for _ in range(64):
            if not context.pending():
                break
            context.iteration(False)
        if check():
            return
        time.sleep(0.005)
    assert check(), "Saved voices GUI did not settle"


def labels(widget):
    values = [widget.get_text()] if isinstance(widget, Gtk.Label) else []
    child = widget.get_first_child()
    while child:
        values += labels(child)
        child = child.get_next_sibling()
    return values


def speaker_labels(page, identifier):
    return labels(page._speaker_rows[identifier][0])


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
    Adw.StyleManager.get_default().set_color_scheme(
        Adw.ColorScheme.FORCE_DARK
        if os.environ.get("CASSINI_SCREENSHOT_SCHEME") == "dark"
        else Adw.ColorScheme.FORCE_LIGHT
    )
    app = CassiniApplication("com.gocassini.VoicesTest", "test", "development")
    app.register(None)
    app.activate()
    window = app.get_active_window()
    until(lambda: not window._pending)
    meeting = next(m for m in window.snapshot.meetings if m.title == "Client call, Rossi & Partners")
    before_audio = {
        p: p.read_bytes() for p in meeting.directory.iterdir() if p.name in ("session.json", "transcript.json")
    }

    def seed_recognised_case():
        seed(app, meeting)
        meta = read_metadata(meeting.directory)
        speakers = meta["speakers"]
        next(s for s in speakers if s["id"] == "marta")["provenance"] = "recognised"
        update_metadata(
            meeting.directory,
            speakers=speakers,
            transcript=dict(meta["transcript"], status="done"),
            etaMinutes=None,
        )

    future = window.monitor._executor.submit(seed_recognised_case)
    until(future.done)
    future.result()
    window.monitor.refresh_now()
    until(
        lambda: any(
            m.key == meeting.key and next(s for s in m.speakers if s.id == "marta").provenance == "recognised"
            for m in window.snapshot.meetings
        )
    )
    meeting = next(m for m in window.snapshot.meetings if m.key == meeting.key)
    window.open_meeting(meeting)
    page = window.meeting_page
    gate = threading.Event()
    blocker = window.monitor._executor.submit(gate.wait, 6)
    until(blocker.running)
    try:
        page.name_speakers("guest")
        dialog = page.speakers_dialog
        dialog.entry.set_text("Giulia")
        before_name = (meeting.directory / "meeting.json").read_bytes()
        assert not dialog.voices_loaded and not dialog.save.get_sensitive()
        dialog.save.emit("clicked")
        assert not dialog.busy and (meeting.directory / "meeting.json").read_bytes() == before_name
    finally:
        gate.set()
    until(lambda: dialog.voice_data is not None)
    assert dialog.remember.get_sensitive() and dialog.remember.get_active()

    def footer_visible():
        shown, bounds = dialog.save.compute_bounds(window)
        return shown and bounds.get_y() >= 0 and bounds.get_y() + bounds.get_height() <= window.get_height()

    until(footer_visible)
    first_voice_row = dialog.voices_list.get_row_at_index(0)
    first_voice_box = first_voice_row.get_child()
    first_avatar = first_voice_box.get_first_child()
    likely_badge = first_voice_box.get_last_child()
    assert first_avatar.get_label() == "G" and first_avatar.has_css_class("speaker-avatar-3")
    assert likely_badge.get_label() == "Likely" and likely_badge.has_css_class("speaker-likely-tag")
    assert not likely_badge.has_css_class("success")
    second_voice_row = dialog.voices_list.get_row_at_index(1)
    dialog.voices_list.emit("row-activated", second_voice_row)
    assert dialog.entry.get_text() == "Luca" and not dialog.duplicate.get_visible() and dialog.save.get_sensitive()
    dialog.entry.set_text("giulia")
    assert dialog.duplicate.get_visible() and not dialog.save.get_sensitive()
    # D-1162: while Save is dimmed, the choice says why.
    assert dialog.duplicate_hint.get_visible()
    assert dialog.duplicate_hint.get_label() == "Pick Same person or Someone else"
    # D-1162: a narrow window stacks the buttons: Save across the width, then Cancel and Merge into….
    dialog._set_narrow(True)
    assert dialog.save.get_parent() is dialog.footer and dialog.footer.get_first_child() is dialog.save
    assert dialog.cancel.get_parent() is dialog.merge.get_parent() is dialog.footer_row
    dialog._set_narrow(False)
    assert dialog.footer_row.get_last_child() is dialog.save and dialog.footer_row.get_first_child() is dialog.merge

    def fit_report():
        adjustment = dialog.body_scroll.get_vadjustment()
        shown, bounds = dialog.save.compute_bounds(dialog)
        return dict(
            footerVisible=footer_visible(),
            saveBottom=bounds.get_y() + bounds.get_height() if shown else None,
            dialog=(dialog.get_width(), dialog.get_height()),
            body=(dialog.body_scroll.get_width(), dialog.duplicate.get_height(), dialog.voices_section.get_height()),
            window=(window.get_width(), window.get_height()),
            scroll=(adjustment.get_upper(), adjustment.get_page_size()),
        )

    try:
        until(
            lambda: (
                footer_visible()
                # Visible sections must be laid out, or a fit check can pass on a stale allocation.
                and dialog.duplicate.get_height() > 0
                and dialog.voices_section.get_height() > 0
                and (save_in_dialog := dialog.save.compute_bounds(dialog))[0]
                and save_in_dialog[1].get_y() + save_in_dialog[1].get_height() <= dialog.get_height()
                # D112: with the speaker row and Background voice too, the body may scroll in a 710 px
                # window; the footer stays put and the last card is reachable inside the body.
                and dialog.background_card.get_height() > 0
                and dialog.body_scroll.get_vadjustment().get_upper()
                >= dialog.background_card.compute_bounds(dialog.body_scroll.get_child())[1].get_y()
                + dialog.background_card.get_height()
            )
        )
    except AssertionError:
        print("Speakers dialog fit:", fit_report(), flush=True)
        raise
    assert dialog.duplicate_title.get_text() == "Giulia is already a saved voice."
    assert '<span weight="600">Giulia</span>' in dialog.duplicate_title.get_label()
    assert "Is this the same person?" not in labels(dialog.duplicate)
    assert dialog.candidate["name"] == "Giulia"
    dialog.same_person.emit("clicked")
    assert not dialog.duplicate.get_visible() and dialog.save.get_sensitive()
    selected = dialog.chosen_voice
    dialog.save.emit("clicked")
    until(lambda: dialog.closed and any(s.name == "Giulia" for s in page.meeting.speakers))
    cache_future = window.monitor._executor.submit(app.voice_store.meeting, meeting.directory)
    until(cache_future.done)
    assert cache_future.result()["speakers"]["guest"]["match"]["voiceId"] == selected
    # Editing a recognised/enrolled name without remembering it still saves the name.
    page.name_speakers("guest")
    dialog = page.speakers_dialog
    until(lambda: dialog.voice_data is not None)
    dialog.entry.set_text("A different person")
    with patch.object(app.voice_store, "remember", side_effect=OSError("disk full")):
        dialog.save.emit("clicked")
        until(lambda: not dialog.busy and dialog.error.get_visible())
        assert not dialog.closed and dialog.save.get_label() == "Try again"
        assert dialog.error.get_label() == "Couldn’t change saved voices. Names in your meetings are kept."
        assert (
            next(s for s in read_metadata(meeting.directory)["speakers"] if s["id"] == "guest")["name"]
            == "A different person"
        )
    dialog.remember.set_active(False)
    assert dialog.retry is None and dialog.save.get_label() == "Save"  # D112: was "Save name"
    dialog.save.emit("clicked")
    until(lambda: dialog.closed)
    # A same-name person can explicitly become a separate private profile.
    page.name_speakers("guest")
    dialog = page.speakers_dialog
    until(lambda: dialog.voice_data is not None)
    dialog.entry.set_text("Marta")
    assert dialog.duplicate.get_visible()
    with patch("cassini_talk.speaker_edits.merge_into", side_effect=OSError("disk full")):
        dialog._merge("marta")
        until(lambda: not dialog.busy and dialog.error.get_visible())
    assert dialog.duplicate.get_visible() and dialog.error.get_visible()
    original_size = window.get_default_size()
    original_height = window.get_height()
    window.set_default_size(1110, 550)
    until(
        lambda: (
            window.get_height() <= 550
            and footer_visible()
            and (merge_bounds := dialog.merge.compute_bounds(window))[0]
            and merge_bounds[1].get_y() >= 0
            and merge_bounds[1].get_y() + merge_bounds[1].get_height() <= window.get_height()
            and (cancel_bounds := dialog.cancel.compute_bounds(window))[0]
            and cancel_bounds[1].get_y() >= 0
            and cancel_bounds[1].get_y() + cancel_bounds[1].get_height() <= window.get_height()
            and dialog.body_scroll.get_vadjustment().get_upper() > dialog.body_scroll.get_vadjustment().get_page_size()
        )
    )
    window.set_default_size(*original_size)
    until(lambda: window.get_height() == original_height and footer_visible())
    dialog.entry.set_text("Marta ")
    dialog.entry.set_text("Marta")
    assert dialog.duplicate.get_visible() and not dialog.error.get_visible()
    dialog.someone_else.emit("clicked")
    assert dialog.save.get_sensitive()
    dialog.save.emit("clicked")
    until(lambda: dialog.closed)
    assert len([v for v in app.voice_store.snapshot()["voices"] if v["name"] == "Marta"]) == 2
    settings = app.settings_dialog = SettingsDialog(app)
    settings.present(window)
    settings.set_visible_page_name("transcription")
    settings._show_voices()
    voices = settings.saved_voices_page
    until(lambda: len(voices.rows) == 5 and not voices._loading)
    first = next(iter(voices.rows))
    assert app.voice_store.snapshot()["voices"][0]["name"] == "Marta"
    assert voices.rows[first].play.get_sensitive()
    from cassini_talk.folder_player import FolderPlayer

    original_init = FolderPlayer.__init__

    def private_player(player, **_kwargs):
        sink = Gst.ElementFactory.make("fakesink", None)
        sink.set_property("sync", True)
        original_init(player, audio_sink=sink)

    with patch.object(FolderPlayer, "__init__", private_player):
        voices.samples[first] = (meeting, 0, 750)
        voices.rows[first].play.emit("clicked")
        until(lambda: voices.player is not None and voices.player.playing)
        assert voices.player._range_end <= voices.player.position + 10000
        player = voices.player
        sources = list(player.sources)
        assert sources and all(source.fd is not None for source in sources)
        until(lambda: voices.player is None)
        assert player._pipeline is None
        # The player's worker closes them once the pipeline is in NULL (D-1437).
        until(lambda: all(source.fd is None for source in sources))
    # A synchronous missing-plugin load error must also release its pipeline.
    from cassini_talk.player import Player

    created = []
    original_player_init = Player.__init__

    def track_player(player):
        original_player_init(player)
        created.append(player)

    voices.samples["broken"] = (
        SimpleNamespace(
            origin="received", directory=root / "broken-received", audio_file=root / "missing.opus", duration_ms=1000
        ),
        0,
        500,
    )
    with (
        patch.object(Player, "__init__", track_player),
        patch("cassini_talk.player.runtime.missing_gst_elements", return_value=["fixture-missing"]),
    ):
        voices._play("broken")
    assert len(created) == 1 and created[0]._pipeline.get_state(0).state == Gst.State.NULL
    assert not created[0]._pipeline.get_bus().handler_is_connected(created[0]._bus_handler)
    assert voices.player is None and voices._sample_pending is None
    del voices.samples["broken"]
    assert "auto" in speaker_labels(page, "marta")
    # Failed Forget retains the previous store, supports Retry, and keeps names.
    before = (app.voice_store.root / "people.json").read_bytes()
    with patch.object(app.voice_store, "forget", side_effect=OSError("unplugged")):
        voices.confirm(app.voice_store.snapshot()["voices"][0])
        voices.confirmation.emit("response", "forget")
        until(lambda: not voices.busy and voices.error.get_visible())
        assert (app.voice_store.root / "people.json").read_bytes() == before
    voices.again.emit("clicked")
    until(lambda: not voices.busy and len(voices.rows) == 4)
    assert first not in voices.rows
    until(lambda: "auto" not in speaker_labels(page, "marta"))
    assert next(s for s in page.meeting.speakers if s.id == "marta").name == "Marta"
    saved_names = (meeting.directory / "meeting.json").read_bytes()
    voices.confirm(None)
    voices.confirmation.emit("response", "forget")
    until(lambda: not voices.busy and not voices.rows)
    assert voices.empty.get_visible() and not voices.everyone.get_sensitive()
    assert (meeting.directory / "meeting.json").read_bytes() == saved_names
    # A future store is byte-preserved and disables all writes and Remember.
    future_file = app.voice_store.root / "people.json"
    future_file.write_text(json.dumps(dict(version=2, generation=2, voices=[])))
    original = future_file.read_bytes()
    future = settings.executor.submit(app.voice_store.refresh)
    until(future.done)
    until(lambda: voices.newer.get_visible())
    assert not voices.everyone.get_sensitive()
    voices._submit(app.voice_store.forget_everyone)
    assert future_file.read_bytes() == original
    settings.close()
    page.name_speakers("guest")
    dialog = page.speakers_dialog
    until(lambda: dialog.voice_state["readOnly"])
    assert not dialog.remember.get_sensitive() and "newer version" in dialog.remember_description.get_label()
    dialog.entry.set_text("Name still editable")
    dialog.save.emit("clicked")
    until(lambda: dialog.closed)
    assert future_file.read_bytes() == original
    assert (
        next(s for s in read_metadata(meeting.directory)["speakers"] if s["id"] == "guest")["name"]
        == "Name still editable"
    )
    assert all(p.read_bytes() == data for p, data in before_audio.items())
    app.begin_exit()
    window.close()
    app.do_shutdown()
    print(
        "PASS UX17 GTK: Remember, duplicate decisions, private write failure/name saved, retry, sample availability, Forget, Forget everyone, future-store read-only"
    )
