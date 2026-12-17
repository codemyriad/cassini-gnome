#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Native model controls drive the real D4 store against tiny loopback weights."""

import hashlib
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
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")
gi.require_version("Gsk", "4.0")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402
from model_removal_ui import answer, assert_low_prominence  # noqa: E402
from painted import painted_node  # noqa: E402
from test_model_download import remote  # noqa: E402

Gio.resources_register(Gio.Resource.load(str(Path(os.environ["ZIRMETO_TEST_BUILD"]) / "src/zirmeto.gresource")))
from zirmeto import parakeet_model  # noqa: E402
from zirmeto.main import ZirmetoApplication  # noqa: E402
from zirmeto.model_download import ModelStore  # noqa: E402
from zirmeto.parakeet_model import MODEL_ID, REVISION  # noqa: E402
from zirmeto.settings_dialog import SettingsDialog  # noqa: E402
from zirmeto.speech_models import SpeechModels  # noqa: E402


def until(check, message="Model GUI did not settle"):
    context = GLib.MainContext.default()
    expired = False

    def expire(*_args):
        nonlocal expired
        expired = True
        return GLib.SOURCE_REMOVE

    guard = GLib.timeout_source_new_seconds(18)
    guard.set_callback(expire)
    guard.attach(context)
    try:
        while not check() and not expired:
            context.iteration(True)
        assert check(), message
    finally:
        guard.destroy()


def capture(window, suffix):
    target = Path(os.environ["ZIRMETO_SCREENSHOT_OUT"])
    target.parent.mkdir(parents=True, exist_ok=True)
    ticks = []
    window.add_tick_callback(lambda *_: (ticks.append(True), len(ticks) < 3)[1])
    window.queue_draw()
    until(lambda: len(ticks) >= 3)
    texture = window.get_renderer().render_texture(painted_node(window), None)
    assert texture.save_to_png(str(target.with_name(target.stem + suffix + ".png")))


fixture = remote.__wrapped__()
server = next(fixture)
try:
    with tempfile.TemporaryDirectory() as temporary:
        tmp = Path(temporary)
        schemas = tmp / "schemas"
        schemas.mkdir()
        shutil.copyfile(ROOT / "data/io.codemyriad.Zirmeto.gschema.xml", schemas / "io.codemyriad.Zirmeto.gschema.xml")
        subprocess.run(["glib-compile-schemas", str(schemas)], check=True)
        os.environ.update(GSETTINGS_SCHEMA_DIR=str(schemas), ZIRMETO_LIBRARY_DIR=str(tmp / "library"))
        Gtk.Settings.get_default().props.gtk_enable_animations = False
        Adw.StyleManager.get_default().set_color_scheme(
            Adw.ColorScheme.FORCE_DARK
            if os.environ.get("ZIRMETO_SCREENSHOT_SCHEME") == "dark"
            else Adw.ColorScheme.FORCE_LIGHT
        )
        server.manifest["models"][0].update(id=MODEL_ID, source_sha256=REVISION)
        with patch.object(
            parakeet_model,
            "FILES",
            {"weights.onnx": (len(server.data), hashlib.sha256(server.data).hexdigest(), len(server.compressed))},
        ):
            app = ZirmetoApplication("com.gozirmeto.SpeechModelsTest", "test", "development")
            app.register(None)
            app.activate()
            window = app.get_active_window()
            window.set_default_size(1130, 730)
            until(lambda: not window._pending)
            app.speech_models = SpeechModels(
                "whistle",
                lambda value: app.recording_settings.set_string("speech-model", value),
                lambda: GLib.idle_add(app._models_changed),
                capable=lambda: True,
                preference=app.recording_settings.get_string("speech-model-preference"),
                persist_preference=lambda value: app.recording_settings.set_string("speech-model-preference", value),
                store=ModelStore(
                    tmp / "models",
                    origin=server.origin,
                    fixture=True,
                    user_agent="CassiniTalk/test (GNOME; Linux; source)",
                ),
            )
            until(lambda: not app.speech_models.snapshot()["busy"])
            notices = []
            add_toast = window.toasts.add_toast

            def toast_shown(toast):
                notices.append(toast.get_title())
                add_toast(toast)

            window.toasts.add_toast = toast_shown
            dialog = app.settings_dialog = SettingsDialog(app)
            dialog.present(window)
            dialog.set_visible_page_name("transcription")
            assert not dialog.parakeet_radio.get_sensitive() and dialog.whistle_radio.get_active()
            assert dialog.parakeet_status.get_label() == "444 MB download"
            assert dialog.parakeet_action.get_label() == "Download" and not server.requests
            until(lambda: dialog.parakeet_suggestion.get_visible())
            app.speech_models.capable = lambda: False
            app.speech_models.refresh_suggestion()
            until(
                lambda: not dialog.parakeet_suggestion.get_visible(),
                "Settings did not remove the ineligible Parakeet suggestion",
            )
            app.speech_models.capable = lambda: True
            app.speech_models.refresh_suggestion()
            until(lambda: dialog.parakeet_suggestion.get_visible())
            capture(window, "-suggestion")
            assert not window.parakeet_suggestion.get_visible()
            assert not app.recording_settings.get_boolean("whistle-transcribed")
            # Complete a real FIFO job against a tiny injected recognizer. The
            # production commit event, not a fabricated Library snapshot, drives D78.
            from durable import Finished
            from test_library import capture as make_capture

            from zirmeto.transcription import TranscriptionQueue

            class Starter:
                def __init__(self, *_args, **_kwargs):
                    pass

                def start(self):
                    pass

                def close(self):
                    pass

                def process_tracks(self, tracks, notify):
                    notify(dict(type="planned", etaMinutes=0))
                    notify(
                        dict(
                            type="progress",
                            etaMinutes=0,
                            trackId=tracks[0]["id"],
                            trackOrder=0,
                            language="en",
                            words=[dict(startMs=0, endMs=10, text="Hello")],
                        )
                    )
                    return dict(diagnostics=[])

            # The meeting lands in the Library, as in production, so the window
            # shows the Library page whose sidebar carries the card (D-1060).
            own = tmp / "library"
            session = make_capture(own)
            finished = Finished()
            queue = TranscriptionQueue(
                lambda _: None,
                finished,
                root=own,
                bundle=tmp,
                client_factory=Starter,
                completed=lambda model: GLib.idle_add(app._model_completed, model),
            )
            try:
                assert queue.enqueue(session.directory)
                finished.wait(1, exactly=True)
                until(lambda: window.parakeet_suggestion.get_visible())
                assert app.recording_settings.get_boolean("whistle-transcribed")
                assert app.recording_settings.get_boolean("parakeet-suggestion-shown")
                # D-1060: a styled card inside the Library sidebar, below its header
                # bar, never a top bar that pushes the window's header bars down.
                suggestion = window.parakeet_suggestion
                assert suggestion.has_css_class("suggestion-card")
                assert suggestion.get_ancestor(Adw.NavigationSplitView) is window.split
                assert suggestion.download is not None and suggestion.download.get_visible()
                # In Settings the Parakeet Ultra row keeps the only Download button.
                assert dialog.parakeet_suggestion.has_css_class("suggestion-card")
                assert dialog.parakeet_suggestion.download is None
                window.monitor.refresh()
                until(lambda: window.root_box.get_visible_child_name() == "library" and window.snapshot.meetings)
                window.open_meeting(window.snapshot.meetings[0])
                dialog.force_close()
                until(lambda: dialog.closed and suggestion.get_mapped() and suggestion.get_height() > 0)
                shell = window.get_content()
                ok, header = window.sidebar_header.compute_bounds(shell)
                assert ok and header.get_y() < 1, header.get_y()
                ok, card = suggestion.compute_bounds(shell)
                assert ok and card.get_y() >= header.get_y() + header.get_height(), (card.get_y(), header.get_height())
                capture(window, "-library-suggestion")
                dialog = app.settings_dialog = SettingsDialog(app)
                dialog.present(window)
                dialog.set_visible_page_name("transcription")
                assert dialog.parakeet_suggestion.get_visible()
                window.parakeet_suggestion.dismiss.emit("clicked")
                until(lambda: not dialog.parakeet_suggestion.get_visible())
                assert not window.parakeet_suggestion.get_visible()
                assert app.recording_settings.get_boolean("parakeet-suggestion-dismissed")
            finally:
                queue.close()
            capture(window, "-available")
            # A failed request stays retryable and never selects the model.
            server.mode = "truncate"
            dialog.parakeet_action.emit("clicked")
            until(
                lambda: not app.speech_models.snapshot()["busy"] and dialog.parakeet_action.get_label() == "Try again"
            )
            assert dialog.parakeet_action.get_label() == "Try again"
            assert "Could not download Parakeet Ultra" in dialog.model_line.get_label()
            server.mode = "normal"
            dialog.parakeet_action.emit("clicked")
            until(
                lambda: (
                    not app.speech_models.snapshot()["busy"]
                    and dialog.parakeet_radio.get_sensitive()
                    and dialog.parakeet_status.get_label() == "In use for new meetings"
                )
            )
            assert dialog.parakeet_radio.get_sensitive() and dialog.parakeet_radio.get_active()
            assert app.recording_settings.get_boolean("parakeet-default-announced")
            assert notices.count("New meetings now use Parakeet Ultra.") == 1
            app._models_changed()
            assert notices.count("New meetings now use Parakeet Ultra.") == 1
            dialog.whistle_radio.set_active(True)
            assert app.recording_settings.get_string("speech-model-preference") == "whistle"
            dialog.parakeet_radio.set_active(True)
            assert app.recording_settings.get_string("speech-model") == MODEL_ID
            assert dialog.parakeet_status.get_label() == "In use for new meetings"
            assert not dialog.whistle_status.get_visible()
            capture(window, "-selected")
            # D117: Remove… is low-prominence and two steps; Cancel and Esc keep the files.
            files = tmp / "models" / MODEL_ID / REVISION
            assert_low_prominence(dialog.parakeet_action)
            dialog.parakeet_action.emit("clicked")
            answer(dialog, until, files, "Parakeet Ultra", cancel_with="Cancel")
            dialog.parakeet_action.emit("clicked")
            answer(dialog, until, files, "Parakeet Ultra", cancel_with="close")
            assert app.recording_settings.get_string("speech-model") == MODEL_ID
            assert dialog.parakeet_status.get_label() == "In use for new meetings"
            dialog.parakeet_action.emit("clicked")
            until(lambda: dialog.removal is not None and dialog.removal.get_mapped())
            capture(window, "-confirm-remove")
            answer(dialog, until, files, "Parakeet Ultra", cancel_with="Remove")
            assert app.recording_settings.get_string("speech-model") == "whistle"
            until(
                lambda: (
                    not app.speech_models.snapshot()["busy"]
                    and not dialog.parakeet_radio.get_sensitive()
                    and dialog.parakeet_action.get_label() == "Download"
                )
            )
            assert dialog.whistle_radio.get_active() and not dialog.parakeet_radio.get_sensitive()
            assert dialog.model_line.get_label() == "Parakeet Ultra was removed. New meetings use Whistle."
            assert not (tmp / "models" / MODEL_ID / REVISION).exists()
            assert not dialog.parakeet_action.has_css_class("flat")  # Download is a regular button again.
            capture(window, "-removed")
            dialog.force_close()
            until(lambda: dialog.closed)
            dialog = app.settings_dialog = SettingsDialog(app)
            dialog.present(window)
            assert not dialog.parakeet_suggestion.get_visible()
            assert notices.count("New meetings now use Parakeet Ultra.") == 1
            dialog.force_close()
            until(lambda: dialog.closed)
            from zirmeto import cohere_model
            from zirmeto.strings import text

            state = app.speech_models.snapshot()
            state.update(available=False, selected=cohere_model.MODEL_ID, notice=None)
            state["cohere"].update(available=True, downloaded=True, busy=False)
            with patch.object(app.speech_models, "snapshot", return_value=state):
                dialog = app.settings_dialog = SettingsDialog(app)
                dialog.present(window)
                dialog.set_visible_page_name("transcription")
                capture(window, "-cohere")
                assert dialog.style_row.get_visible() and dialog.style_row.get_selected() == 0
                app.recording_settings.set_boolean("transcript-style-upgrade", True)
                app._model_notices()
                app._model_notices()
                assert notices.count(text("settings.transcriptStyle.upgrade")) == 1
                dialog.style_row.set_selected(1)
                assert app.recording_settings.get_string("transcript-style") == "verbatim"
                assert dialog.cohere_radio.get_active()
                state["selected"] = "whistle"
                dialog.render_models()
                assert not dialog.style_row.get_visible()
                state["selected"] = cohere_model.MODEL_ID
                dialog.render_models()
                assert dialog.style_row.get_selected() == 1
                dialog.force_close()
                until(lambda: dialog.closed)
            app.begin_exit()
            window.close()
            app.do_shutdown()
            assert "onnxruntime" not in sys.modules and "zirmeto.parakeet" not in sys.modules
            print("PASS speech models: Download/retry/selection/two-step Remove, persisted fallback, no engine in GTK")
finally:
    fixture.close()
