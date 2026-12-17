# main.py
#
# Copyright 2026 Codemyriad OÜ
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

import logging
import os
import sys
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import gi

from .adw_compat import install_dialog_close_fix
from .css_compat import LEGACY_BASE_SUFFIX, LegacyStyle
from .i18n import gettext as _
from .storage_compat import META

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")

from gi.repository import Adw, Gio, GLib, Gst, Gtk  # noqa: E402

LOG = logging.getLogger(__name__)

RESOURCE = "/io/codemyriad/Zirmeto"
LEGACY_CSS = (Gtk.get_major_version(), Gtk.get_minor_version()) < (4, 20)
install_dialog_close_fix()


def _auto_write_enabled(app):
    """Whether a stopped capture is written down without the user's Transcribe (not in `recordOnly`)."""
    from .transcription import auto_write_enabled

    return auto_write_enabled(app)


class ZirmetoApplication(Adw.Application):
    """The application: one window per open meeting."""

    # D-1117/D111: no UI chooses this yet; transcribeWhileRecording is the shipped default.
    transcription_mode = "transcribeWhileRecording"

    def __init__(self, application_id, version, profile, *, installed_build=None):
        super().__init__(
            application_id=application_id,
            flags=Gio.ApplicationFlags.HANDLES_OPEN,
            resource_base_path=RESOURCE + LEGACY_BASE_SUFFIX if LEGACY_CSS else RESOURCE,
        )
        self._legacy_style = None
        self.version = version
        self.profile = profile
        from .build_refresh import BuildRefresh

        self.build_refresh = BuildRefresh(self, installed_build) if installed_build else None
        self._resume_background = False
        self._resume_automatic = False
        self._resume_writing = False
        self._resume_record = False
        self.settings_schema = "io.codemyriad.Zirmeto"
        self._recording_settings = None
        self._watchdog = None
        self._startup_finished = False
        self._startup_fallback_source = 0
        self._startup_paint_connection = None
        self.transcriber = None
        self.summaries = None
        self._summary_pending = set()
        self.library_recovery = None
        self.speech_models = None
        self.embedding_models = None
        self._embedding_installed = False
        self.diarization_models = None
        self.voice_models = None
        self._voice_library_keys = None
        self._voice_matches = frozenset()
        from .voice_store import VoiceStore

        self.voice_store = VoiceStore(changed=lambda: GLib.idle_add(self._voices_changed))
        self.voice_backfill = None
        from .voice_enroll import VoiceSetup

        self.voice_setup = VoiceSetup()
        # D103 §3: the voices question over the first meeting with speakers.
        # Screenshot runs keep it away unless a test turns it on.
        self.voice_question_enabled = os.environ.get("ZIRMETO_SCREENSHOT_ISOLATED") != "1"
        self.voice_question = None
        self._transcription_holds = 0
        self._transcription_stops = set()
        self._transcription_generation = 0
        self._quitting = False
        self._exit_begun = False  # begin_exit ran: services are shut down for good.
        self._capture_background = False
        self._capture_confirmation = None
        self._browser_stops = set()
        self._browser_stopped = set()  # Stopped folders the service has not yet pushed as stopping or gone.
        self._browser_stop_repeats = {}
        self._capture_exiting = False
        self._closing_background_windows = False
        # Screenshot runs keep the "Write it down" actions visible but never
        # start the engine. Otherwise both need the bundle and its runtime.
        screenshot = os.environ.get("ZIRMETO_SCREENSHOT_ISOLATED") == "1"
        self.writing_unavailable = None if screenshot else self._writing_unavailable()
        self.transcription_enabled = not screenshot and self.writing_unavailable is None
        self._permission_sources = set()
        self._shortcut_saved_pending = set()
        self.native_captures = {}
        self._last_native = None
        self._observed_saving_directories: tuple[str, ...] = ()
        # The browser service's state, as BrowserWatch's persistent link pushes it.
        self._browser_snapshot = {}
        self._automatic_notified = set()
        self._discarded_paths = set()
        self.browser_watch = None
        self._companion_ready = not self.in_flatpak
        self.browser_connection = None
        self._browser_seen_saved = None
        self._browser_listeners = []
        self._auto_recording_held = False
        self._auto_recording_pending = None
        self._auto_recording_request = 0
        self._auto_recording_revision = 0
        self._record_start_future = None
        self._source_changes = {}
        self._record_start_group = None
        self._record_start_generation = 0
        self._record_start_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-rec-start")
        self._native_held = False
        self._recording_cookie = 0
        self.recording_error = None
        # D58: the start banner when nothing opened; catalog copy, never raw text.
        self.recording_failure = None
        # R82 §2 (D17): one entry per meeting that failed while others started.
        self.recording_failures = []
        self.record_first = None
        self.settings_dialog = None
        # D60: the test recording; a real Start always discards it.
        self.sound_check = None
        self.sound_check_dialog = None
        self.shortcuts_dialog = None
        self.trash_dialog = None
        self.help_dialog = None
        self.library_relocator = None
        self.comfort = None
        self.global_shortcut = None
        from .background_recording import BackgroundRecording

        self.background_recording = BackgroundRecording(self.get_application_id(), native=not self.in_flatpak)
        from .windowless import WindowlessBackground

        self.windowless_background = WindowlessBackground(self)
        self.status_notifier = None
        self._sni_activation_token = ""
        self._pending_recording = None
        from .meeting_trash import MeetingTrash

        self.meeting_trash = MeetingTrash(self)
        from .library_warm import WarmLibrary

        # D-1274: a reopened window draws the last Library at once from a warm scanner.
        self.warm_library = WarmLibrary()
        self.set_option_context_parameter_string(_("[FILE…]"))

        self._add_action("open", self.on_open, ["<primary>o"])
        self._add_action("about", self.on_about)
        self._add_action("shortcuts", self.on_shortcuts, ["<primary>question"])
        self._add_action("trash", self.on_trash)
        self._add_action("help", self.on_help, ["F1"])
        self._add_action("preferences", self.on_preferences, ["<primary>comma"])
        self._add_action("quit", self.on_quit, ["<primary>q"])
        self._add_action("stop-and-quit", self.on_stop_and_quit)
        self._add_action("restart", self.on_restart)
        self._add_action("record", self.on_record, ["<primary>r"])
        self._add_action("stop-recording", self.on_stop_recording)
        self._add_action("resume-browser-recording", self.on_resume_browser_recording)
        self._add_action("open-recording", self.on_open_recording)
        self._add_action("show-recording", self.on_show_recording, parameter_type=GLib.VariantType.new("s"))
        string = GLib.VariantType.new("s")
        self._add_action("stop-browser-recording", self.on_stop_browser_recording, parameter_type=string)
        self._add_action("discard-browser-recording", self.on_discard_browser_recording, parameter_type=string)
        self.set_accels_for_action("window.close", ["<primary>w"])
        self.set_accels_for_action("win.play-pause", ["space", "AudioPlay", "AudioPause"])
        self.set_accels_for_action("win.skip-back", ["Left"])
        self.set_accels_for_action("win.skip-forward", ["Right"])
        self.set_accels_for_action("win.back-library", ["<alt>Left"])
        self.set_accels_for_action("win.rename", ["F2"])
        self.set_accels_for_action("win.search", ["<primary>f"])
        self.set_accels_for_action("win.export", ["<primary><shift>e"])
        self.set_accels_for_action("win.mark-moment", ["<primary><shift>m"])  # D116

    def do_startup(self):
        Adw.Application.do_startup(self)
        from .model_download import model_root
        from .summary_service import PREVIEW, SummaryService

        preview = os.getenv(PREVIEW)
        self.summaries = SummaryService(
            preview or model_root(),
            Gio.Settings.new(self.settings_schema) if preview else None,
            GLib.idle_add,
            self._summary_changed,
            lambda: self._quitting or self._transcription_holds or self.live_recording_directories(),
            self.version,
            self,
        )
        if LEGACY_CSS:
            # GTK through 4.18 cannot select the dark @media rules.
            self._legacy_style = LegacyStyle(RESOURCE)
        if self.build_refresh:
            self.build_refresh.installed.announce()
        # Restore the armed state before Watch can publish its first snapshot.
        self._restore_automatic()
        from .status_notifier import StatusNotifier

        if self.get_dbus_connection() is not None:
            self.status_notifier = StatusNotifier(self, changed=self.windowless_background.indicator_ready)
        from .main_loop_watchdog import MainLoopWatchdog

        self._watchdog = MainLoopWatchdog(armed=False)
        Gst.init(None)
        from .recording_comfort import RecordingComfort

        self.comfort = RecordingComfort(self, automatic=os.environ.get("ZIRMETO_SCREENSHOT_ISOLATED") != "1")
        if os.environ.get("ZIRMETO_SCREENSHOT_ISOLATED") != "1":
            from .browser_connection import BrowserConnection

            self.browser_connection = BrowserConnection(
                self._browser_connection_changed,
                available=not self.in_flatpak,
                ever_connected=self.recording_settings.get_boolean("browser-ever-connected"),
            )
            self.browser_connection.trigger()
        from .sherpa_runtime import available as parakeet_available
        from .transcribe_runtime import available as cohere_available

        has_parakeet = parakeet_available()
        has_cohere = cohere_available()
        from . import embedding_model
        from .model_download import ModelStore, installed_packaging, user_agent

        store = ModelStore(user_agent=user_agent(self.version, installed_packaging()))
        if embedding_model.available():
            from .embedding_models import EmbeddingModels

            self.embedding_models = EmbeddingModels(lambda: GLib.idle_add(self._embedding_changed), store=store)
        if self.writing_available and (has_parakeet or has_cohere):
            from .speech_models import SpeechModels

            # Remember upgrade eligibility before automatic model selection changes any keys.
            settings = self.recording_settings
            if settings.get_user_value("transcript-style-upgrade") is None:
                settings.set_boolean("transcript-style-upgrade", settings.get_user_value("speech-model") is not None)
            self.speech_models = SpeechModels(
                self.recording_settings.get_string("speech-model"),
                lambda value: self.recording_settings.set_string("speech-model", value),
                lambda: GLib.idle_add(self._models_changed),
                store=store,
                parakeet_available=lambda: has_parakeet,
                cohere_available=lambda: has_cohere,
                preference=self.recording_settings.get_string("speech-model-preference"),
                legacy_whistle=(
                    self.recording_settings.get_user_value("speech-model-preference") is None
                    and self.recording_settings.get_user_value("speech-model") is not None
                    and self.recording_settings.get_string("speech-model") == "whistle"
                ),
                persist_preference=lambda value: self.recording_settings.set_string("speech-model-preference", value),
                defer_inspect=True,
            )
            if os.environ.get("ZIRMETO_SCREENSHOT_BOARD"):
                # D-1242: boards look the same on every machine, so the D78 Parakeet suggestion
                # (RAM and free disk of the host) never shows in them.
                self.speech_models.capable = lambda: False
            if has_parakeet:
                from .diarization_models import DiarizationModels
                from .transcription import bundle_path

                self.diarization_models = DiarizationModels(
                    bundle_path(), lambda: GLib.idle_add(self._models_changed), store=store, defer_inspect=True
                )
                from .voice_models import VoiceModels

                self.voice_models = VoiceModels(
                    bundle_path(),
                    lambda: GLib.idle_add(self._models_changed),
                    store=store,
                    enabled=lambda: bool(self.diarization_models.snapshot().get("ready")),
                    defer_inspect=True,
                )
        self._schedule_startup_fallback(500)
        import threading

        threading.Thread(target=self._load_voices, name="ct-voices-load", daemon=True).start()
        from .sound_check import SoundCheck

        self.sound_check = SoundCheck(application=self)  # Held while a discarded test is deleted.
        self.sound_check.sweep()  # A crash can leave a test folder behind.
        from .voice_backfill import VoiceBackfill

        self.voice_backfill = VoiceBackfill(self)
        from .library_relocator import LibraryRelocator

        self.library_relocator = LibraryRelocator(self)
        if os.environ.get("ZIRMETO_SCREENSHOT_ISOLATED") != "1":
            from .library_recovery import LibraryRecovery

            self.library_recovery = LibraryRecovery(self)
        if (
            not os.environ.get("ZIRMETO_SCREENSHOT_ISOLATED")
            and not os.environ.get("ZIRMETO_ISOLATED_AUDIO")
            and self.recording_settings.get_boolean("record-shortcut-enabled")
        ):
            from .global_shortcut import GlobalShortcut

            self.global_shortcut = GlobalShortcut(self.on_global_record, settings=self.recording_settings)

    def configure_global_shortcut(self):
        """Only Settings may initiate the first desktop permission request."""
        shortcut = self.global_shortcut
        if shortcut and not shortcut.closed and not shortcut.error:
            if shortcut.bound:
                shortcut.configure()
            return
        if shortcut:
            shortcut.close()
        from .global_shortcut import GlobalShortcut

        self.global_shortcut = GlobalShortcut(self.on_global_record, settings=self.recording_settings)

    def _add_action(self, name, callback, accels=None, *, parameter_type=None):
        action = Gio.SimpleAction.new(name, parameter_type)
        action.connect("activate", callback)
        self.add_action(action)
        if accels:
            self.set_accels_for_action(f"app.{name}", accels)

    def watch_player(self, player):
        """Only one app plays at a time; recording devices are independent."""
        if getattr(player, "_zirmeto_watched", False):
            return
        player._zirmeto_watched = True

        def playing_changed(active, _property):
            if active.playing:
                for window in self.get_windows():
                    other = getattr(window, "player", None)
                    if other is not None and other is not active and other.playing:
                        other.pause()

        player.connect("notify::playing", playing_changed)

    def _restore_automatic(self):
        if self._resume_automatic:
            self.set_auto_recording_hold(True)
            self._resume_automatic = False

    def _take_resume_intent(self):
        self._restore_automatic()
        background, self._resume_background = self._resume_background, False
        record, self._resume_record = self._resume_record, False
        return background, record

    def do_activate(self):
        background, record = self._take_resume_intent()

        def callback():
            window = self._activate_current(background=background)
            if record and not self._exit_held():
                self._record_current()
            return window

        if self.build_refresh:
            self.build_refresh.check(callback, show=not background, record=record)
        else:
            callback()

    def _exit_held(self):
        """The exit began and a discarded test still holds the app (D60)."""
        return self._exit_begun and self.sound_check is not None and self.sound_check.held

    def _activate_current(self, *, background=False):
        if self._exit_held():
            # A launch while that hold delays the exit: a window now would have
            # no recorder, test or models behind it. The next launch opens. A
            # launch after any other exit still reopens (pushed playback).
            LOG.info("Ignored an activation during exit")
            return None
        self._quitting = False
        if background and not self._resume_writing:
            return None
        if self.browser_connection:
            self.browser_connection.trigger()
        from .library_window import LibraryWindow

        window = next((w for w in self.get_windows() if isinstance(w, LibraryWindow)), None)
        if window is None:
            window = LibraryWindow(self)
        if background:
            # A hidden observer resumes queued writing from the previous build,
            # then retires. Only real automatic-recording/job holds remain.
            GLib.idle_add(self._finish_startup, priority=GLib.PRIORITY_LOW)
            self.hold()

            def scanned():
                if window._pending and not self._quitting:
                    return GLib.SOURCE_CONTINUE
                from .capture_guard import finish_close

                finish_close(self, [window], background=True)
                self.release()
                return GLib.SOURCE_REMOVE

            GLib.timeout_add(100, scanned)
        else:
            if self._sni_activation_token:
                window.set_startup_id(self._sni_activation_token)
                self._sni_activation_token = ""
            window.present()
            if hasattr(self, "_complete_startup_after_paint"):
                self._complete_startup_after_paint(window)
            self._model_notices()
            self.windowless_background.refresh()
            from .capture_guard import refresh_capture_background

            refresh_capture_background(self)
        return window

    def _clear_startup_paint(self):
        connection = getattr(self, "_startup_paint_connection", None)
        if connection is not None:
            clock, handler = connection
            self._startup_paint_connection = None
            clock.disconnect(handler)

    def _clear_startup_hooks(self):
        ZirmetoApplication._clear_startup_paint(self)
        source = getattr(self, "_startup_fallback_source", 0)
        if source:
            GLib.source_remove(source)
            self._startup_fallback_source = 0

    def _schedule_startup_fallback(self, delay_ms):
        if self._startup_finished or self._exit_begun:
            return
        if self._startup_fallback_source:
            GLib.source_remove(self._startup_fallback_source)
        self._startup_fallback_source = GLib.timeout_add(delay_ms, self._finish_startup, priority=GLib.PRIORITY_LOW)

    def _complete_startup_after_paint(self, window):
        if self._startup_finished or self._exit_begun:
            return
        self._schedule_startup_fallback(1000)
        if self._startup_paint_connection is not None:
            return
        clock = window.get_frame_clock()
        if clock is None:
            return

        def painted(_clock):
            self._clear_startup_paint()
            GLib.idle_add(self._finish_startup, priority=GLib.PRIORITY_LOW)

        self._startup_paint_connection = (clock, clock.connect("after-paint", painted))

    def _inspect_startup_models(self, models):
        from concurrent.futures import CancelledError
        from contextlib import suppress

        for model in models:
            if self._exit_begun:
                return
            with suppress(CancelledError):
                model.wait_inspected()

    def _finish_startup(self):
        self._clear_startup_hooks()
        if self._startup_finished or self._exit_begun:
            return GLib.SOURCE_REMOVE
        self._startup_finished = True
        if self._watchdog:
            self._watchdog.arm()
        models = [
            m
            for m in (self.speech_models, self.diarization_models, self.voice_models, self.embedding_models)
            if m is not None
        ]
        if models:
            import threading

            threading.Thread(
                target=self._inspect_startup_models, args=(models,), name="ct-model-load", daemon=True
            ).start()
        return GLib.SOURCE_REMOVE

    def on_restart(self, *_args):
        if self.build_refresh:
            self.build_refresh.check(show=True)

    def do_open(self, files, _n_files, _hint):
        # Deep links activate the Library only. Never treat a URI as a local import or recording command.
        files = [file for file in files if not (isinstance(file, Gio.File) and file.has_uri_scheme("zirmeto"))]
        # GApplication dispatches Open instead of Activate when a restart also
        # carries files. Consume the same one-shot recording/background intent.
        _background, record = self._take_resume_intent()

        def opened():
            window = self._activate_current()
            if window is None:
                return
            if hasattr(window, "open_files"):
                window.open_files(files)
            else:
                for file in files:
                    window.open_file(file)
            if record:
                self._record_current()

        if self.build_refresh:
            self.build_refresh.check(opened, show=True, files=[f.get_uri() for f in files], record=record)
        else:
            opened()

    def open_in_new_window(self, file):
        """Import/open only after the installed build check completes."""

        def callback():
            window = self._activate_current()
            return window.open_file(file) if window is not None else None

        if self.build_refresh:
            self.build_refresh.check(callback, show=True, files=[file.get_uri()])
        else:
            callback()

    def on_open(self, *_args):
        from .import_types import picker_mime_types
        from .strings import text

        dialog = Gtk.FileDialog(title=text("import.action"))
        meetings = Gtk.FileFilter()

        meetings.set_name(text("import.filter.supported"))
        # W0.7 / L-25: decided contract mimeTypes only. GtkFileFilter matches MIME
        # subclasses, so audio/ogg or application/ogg would also offer Ogg
        # video (.ogv) and unsupported FLAC-in-Ogg; no audio suffix globs either.
        for mime in (*picker_mime_types(), "application/zip"):
            meetings.add_mime_type(mime)
        meetings.add_suffix("zip")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(meetings)
        # D-1061: no developer-only session.json filter here; session.json and
        # Recording-* folders still open from the command line / open_file.
        dialog.set_filters(filters)
        dialog.set_default_filter(meetings)
        dialog.open_multiple(self.get_active_window(), None, self._on_open_chosen)

    def _on_open_chosen(self, dialog, result):
        try:
            files = dialog.open_multiple_finish(result)
        except GLib.Error:
            return
        chosen = [files.get_item(i) for i in range(files.get_n_items())]
        if chosen:
            self.do_open(chosen, len(chosen), "")

    def confirm_capture_close(self, window, *, quitting=False, force_stop=False):
        from .capture_guard import confirm_capture_close

        return confirm_capture_close(self, window, quitting=quitting, force_stop=force_stop)

    def on_quit(self, *_args):
        if self.confirm_capture_close(self.get_active_window(), quitting=True):
            return
        self.finish_quit()

    def on_stop_and_quit(self, *_args):
        # The top-bar menu's Quit: the window may be open but hidden behind
        # the meeting, so never ask there. Stop, keep the audio, and exit.
        if self.confirm_capture_close(self.get_active_window(), quitting=True, force_stop=True):
            return
        self.finish_quit()

    def finish_quit(self, *, trash_flushed=False):
        if not trash_flushed and self.meeting_trash.flush(self.finish_quit):
            return
        from .capture_guard import finish_close

        self.begin_exit()
        finish_close(self, list(self.get_windows()))
        # D60: quit() ignores holds, so wait until a discarded test is deleted.
        if self.sound_check and self.sound_check.flush(self.quit):
            return
        self.quit()

    @property
    def in_flatpak(self):
        from .companion import in_flatpak

        return in_flatpak()

    @property
    def browser_companion_available(self):
        return self._companion_ready

    def _start_browser_watch(self):
        if self.browser_watch is None and os.environ.get("ZIRMETO_SCREENSHOT_ISOLATED") != "1":
            from .browser_watch import BrowserWatch

            self.browser_watch = BrowserWatch(
                self._browser_changed,
                profiles_changed=self.retry_browser_connection,
                absent=self._browser_absent,
                incompatible=self._browser_incompatible,
            )

    def _stop_browser_watch(self):
        """The companion went unavailable: nothing pushes state any more."""
        if self.browser_watch:
            self.browser_watch.close()
            self.browser_watch = None
        self._browser_absent()

    def retry_browser_connection(self, *_, force=False):
        if self.browser_connection and not self._quitting:
            self.browser_connection.trigger(force=force)

    def _browser_connection_changed(self):
        if self._quitting:
            return GLib.SOURCE_REMOVE
        if self.browser_connection.ever_connected and not self.recording_settings.get_boolean("browser-ever-connected"):
            self.recording_settings.set_boolean("browser-ever-connected", True)
        previous = self._companion_ready
        self._companion_ready = self.browser_connection.available
        if self._companion_ready:
            self._start_browser_watch()
        elif self.browser_watch:
            self._stop_browser_watch()
        for window in self.get_windows():
            if previous != self._companion_ready and hasattr(window, "companion_available_changed"):
                window.companion_available_changed()
            if hasattr(window, "browser_connection_changed"):
                window.browser_connection_changed()
        if self.settings_dialog and not self.settings_dialog.closed:
            if previous != self._companion_ready:
                self.settings_dialog.refresh()
            else:
                self.settings_dialog.render_browser()
        dialog = getattr(self, "companion_setup", None)
        if dialog and not dialog.closed:
            dialog.render()
        return GLib.SOURCE_REMOVE

    def on_companion_setup(self, *_args, parent=None):
        started = time.monotonic()
        if not self.browser_companion_available:
            LOG.warning("Companion setup unavailable; sheet not presented")
            return None
        from .companion_setup import CompanionSetup

        target = parent or self.get_active_window()
        dialog = getattr(self, "companion_setup", None)
        if dialog is not None and (dialog.closed or dialog.get_root() is not (target.get_root() or target)):
            if not dialog.closed:
                dialog.discard()
            dialog = None
        if dialog is None:
            dialog = self.companion_setup = CompanionSetup(self)
        dialog.present(target)
        # User intent permits this build to own registration. Only schedule a
        # worker after presenting the sheet; never launch a browser here.
        GLib.idle_add(lambda: self.retry_browser_connection(force=True) or False)

        def mapped(*_args):
            if dialog.get_mapped():
                LOG.warning("Companion setup click to mapped: %.1f ms", (time.monotonic() - started) * 1000)
                if handler:
                    dialog.disconnect(handler)

        handler = 0
        if dialog.get_mapped():
            mapped()
        else:
            handler = dialog.connect("notify::mapped", mapped)
        return dialog

    def on_companion_add(self, *_args, parent=None, local=None):
        dialog = self.on_companion_setup(parent=parent)
        if dialog:
            # An outer entry only presents/configures the sheet. Its own
            # first-step button starts preparation or opens the store.
            dialog.prefer_local = bool(local)
            dialog.render()
        return dialog

    @property
    def recording_settings(self):
        if self._recording_settings is None:
            from .identity import settings
            from .voice_enroll import carry_voice_answer

            self._recording_settings = settings()
            carry_voice_answer(self._recording_settings)
        return self._recording_settings

    @property
    def recorder(self):
        """The earliest active native capture for existing meter clients."""
        from .capture_guard import recorder_busy

        active = [r for r in self.native_captures.values() if recorder_busy(r)]
        return min(active, key=lambda r: getattr(r, "_start_us", 0)) if active else self._last_native

    @recorder.setter
    def recorder(self, value):
        # Older embedded clients can supply a controller, without displacing
        # another session. All recording control enumerates the registry.
        if value is not None:
            self.native_captures[str(uuid4())] = value
        self._last_native = value

    def native_recorder_for(self, directory):
        from pathlib import Path

        return next(
            (
                r
                for r in self.native_captures.values()
                if r.session and r.session.directory.resolve() == Path(directory).resolve()
            ),
            None,
        )

    def set_auto_recording_hold(self, enabled):
        enabled = bool(enabled) and not self._quitting
        if enabled and not self._auto_recording_held:
            self.hold()
            self._auto_recording_held = True
        elif not enabled and self._auto_recording_held:
            self._auto_recording_held = False
            self.release()

    def begin_auto_recording_change(self, enabled):
        self._auto_recording_request += 1
        token = self._auto_recording_request
        self._auto_recording_pending = (token, enabled)
        self.hold()  # Keep an accepted preference write alive after its dialog closes.
        self.set_auto_recording_hold(enabled)
        return token

    def finish_auto_recording_change(self, token, snapshot, _received_at=None):
        if self._auto_recording_pending and self._auto_recording_pending[0] == token:
            self._auto_recording_pending = None
            if snapshot is not None:
                self._browser_changed(snapshot, reply=True)
            else:
                self.set_auto_recording_hold(self._browser_snapshot.get("autoRecord", False))
        self.release()
        return False

    def _browser_changed(self, snapshot, *, reply=False):
        """The service pushed its state (BrowserWatch), or a request's reply
        carries it. Pushes arrive in order on one link, so the newest is the
        state; a reply only brings its automatic-recording preference."""
        if reply:
            snapshot = dict(
                self._browser_snapshot,
                autoRecord=snapshot.get("autoRecord", False),
                autoRecordRevision=snapshot.get("autoRecordRevision", 0),
            )
        was_recording = any(s.get("recording") for s in self._browser_snapshot.get("statuses", ()))
        snapshot = dict(snapshot)
        revision = snapshot.get("autoRecordRevision", 0)
        if type(revision) is not int or revision < self._auto_recording_revision:
            snapshot["autoRecord"] = self._browser_snapshot.get("autoRecord", False)
        else:
            self._auto_recording_revision = revision
        self._browser_snapshot = snapshot
        self._prune_browser_stopped(snapshot)
        if getattr(self, "recording_failures", None):
            self._prune_recording_failures(snapshot)
        for status in snapshot.get("statuses", []):
            self._permission_sources.update(
                kind for kind in status.get("permittedSources", []) if kind in ("microphone", "system")
            )
        if self.browser_connection:
            self.browser_connection.observe(snapshot)
        self.observe_automatic_recordings(snapshot)
        self.observe_browser_recordings(snapshot, self._browser_seen_saved)
        self._browser_seen_saved = {r["path"] for r in snapshot.get("recordings", []) if isinstance(r.get("path"), str)}
        desired = self._auto_recording_pending
        self.set_auto_recording_hold(desired[1] if desired else snapshot.get("autoRecord", False))
        for window in self.get_windows():
            window._browser_snapshot = snapshot
            if (source := getattr(window, "_activity_source", None)) is not None:
                source.update(snapshot)
        for listener in list(self._browser_listeners):
            listener(snapshot)
        self._native_changed()
        if self.build_refresh:
            if was_recording and not any(s.get("recording") for s in snapshot.get("statuses", ())):
                self.build_refresh.check()
            else:
                self.build_refresh.capture_changed()

    def _prune_browser_stopped(self, snapshot):
        """Keep a returned Stop showing as saving only while the service still
        reports that folder recording without having pushed it stopping."""
        from .library import meeting_id

        if not self._browser_stopped:
            return
        recording = {
            meeting_id(Path(status["path"]))
            for status in snapshot.get("statuses", ())
            if status.get("recording") and not status.get("stopping") and isinstance(status.get("path"), str)
        }
        self._browser_stopped = {path for path in self._browser_stopped if meeting_id(Path(path)) in recording}

    def add_browser_listener(self, listener):
        """listener(snapshot) for each pushed state (Settings, Companion setup); returns a remover."""
        self._browser_listeners.append(listener)
        return lambda: listener in self._browser_listeners and self._browser_listeners.remove(listener)

    def _browser_incompatible(self, *_args):
        """The running browser service speaks another protocol (brokerStale).
        It is kept, never replaced (D-1406): the status says so until a
        compatible service answers (it ends itself once idle)."""
        if self.browser_connection:
            self.browser_connection.mark_broker_stale()

    def _browser_absent(self, *_args):
        """The service's link is gone, or no service runs: nothing records."""
        if self._browser_snapshot.get("statuses"):
            self._browser_changed(dict(self._browser_snapshot, statuses=[]))

    def browser_capture_active(self):
        """Whether a browser recording runs (one that only saves is not one)."""
        return any(s.get("recording") for s in self._browser_snapshot.get("statuses", []))

    def recording_to_stop(self):
        """What Record stops, named: a recording that runs or starts. A browser
        capture that only saves (stopped, still publishing) is not one: Record
        then starts a new recording (D18) instead of a silent Stop. A test
        recording never counts."""
        from .capture_guard import recorder_busy

        reasons = []
        if self._record_start_future:
            reasons.append("start")
        if any(
            (s.get("phase") == "recording" if "phase" in s else s.get("recording"))
            for s in self._browser_snapshot.get("statuses", [])
        ):
            reasons.append("browser")
        if any(recorder_busy(r) for r in self.native_captures.values()):
            reasons.append("native")
        return reasons

    def retry_recording(self):
        """The start banner's Try again: Record again, unless something records."""
        self.recording_failure = None
        if not self.recording_to_stop():
            self.on_record()
        self._native_changed()

    def on_record(self, *_args):
        # A test recording is not a recording: Record starts one (D60).
        if reasons := self.recording_to_stop():
            from .installed_build import lifecycle_log

            # A Stop is silent otherwise: name what it stopped.
            lifecycle_log("Record stops the current recording (%s)", ", ".join(dict.fromkeys(reasons)))
            self.on_stop_recording()
            return

        def record():
            if self._activate_current() is not None:
                self._record_current()

        if self.build_refresh:
            self.build_refresh.check(record, show=True, record=True)
        else:
            record()

    def on_resume_browser_recording(self, *_args):
        # An old notification can be clicked after a new capture has started.
        if self.recording_to_stop():
            return

        def resume():
            if self._activate_current() is not None and not self.recording_to_stop():
                self._show_record_first()

        if self.build_refresh:
            self.build_refresh.check(resume, show=True, record=True)
        else:
            resume()

    def _record_current(self):
        if self.recording_settings.get_boolean("skip-record-first"):
            self.start_recordings()
        else:
            self._show_record_first()

    def _show_record_first(self):
        if not self.record_first:
            from .record_first import RecordFirst

            self.record_first = RecordFirst(self, self.get_active_window())
            self.record_first.connect("closed", lambda *_: setattr(self, "record_first", None))

    def on_global_record(self, *_):
        active = bool(self.recording_to_stop())
        if active and not any(w.is_active() for w in self.get_windows()):
            from pathlib import Path

            self._shortcut_saved_pending.update(
                str(r.session.directory.resolve()) for r in self.native_captures.values() if r.session
            )
            self._shortcut_saved_pending.update(
                str(Path(s["path"]).resolve())
                for s in self._browser_snapshot.get("statuses", [])
                if s.get("recording") and isinstance(s.get("path"), str)
            )
        if (
            not active
            and self.recording_settings.get_boolean("skip-record-first")
            and self.get_windows()
            and not any(w.get_visible() for w in self.get_windows())
        ):
            self.start_recordings()
        else:
            self.on_record()

    def recording_active(self):
        """Whether a recording runs or starts: native, browser or automatic.
        A test recording never counts."""
        from .capture_guard import recorder_busy

        return bool(
            self._record_start_future
            or self.browser_capture_active()
            or any(recorder_busy(r) for r in self.native_captures.values())
        )

    def can_test_recording(self):
        """D60: no test while any recording runs, and one test at a time."""
        check = self.sound_check
        return bool(
            check and not self._quitting and not check.closed and not check.busy and not self.recording_active()
        )

    def start_test_recording(self, *, test=False):
        if not self.can_test_recording():
            return False
        self.sound_check.start(test=test)
        return True

    def open_test_recording(self, parent):
        """D60: start a test and show it over parent (Settings or the first-run step)."""
        from .sound_check_dialog import SoundCheckDialog

        if not self.start_test_recording():
            return None
        self.sound_check_dialog = SoundCheckDialog(self, parent)
        return self.sound_check_dialog

    def discard_test_recording(self):
        """A real Start wins (D60 point 2): the test stops, is deleted and shows no result."""
        if self.sound_check and self.sound_check.state != "idle":
            self.sound_check.cancel()

    def start_recordings(self):
        from . import browser_service

        if self._record_start_future is not None or self._quitting:
            return
        self.discard_test_recording()
        # A new Record replaces any earlier start error, including a D17
        # partial start's, on the browser path too.
        self.recording_failure = None
        self.recording_error = None
        self.recording_failures = []
        if not self.browser_companion_available:
            self.start_native()
            return
        self._record_start_generation += 1
        generation = self._record_start_generation
        group = self._record_start_group = str(uuid4())
        for window in self.get_windows():
            player = getattr(window, "player", None)
            if player is not None and player.playing:
                player.pause()
        self.hold()

        def start():
            target = browser_service.ensure_service()
            reply = browser_service.request("start-all", path=target, groupId=group)
            return reply

        self._record_start_future = self._record_start_executor.submit(start)
        self._record_start_future.add_done_callback(
            lambda future: GLib.idle_add(self._recordings_started, future, generation, None)
        )

    def retry_meeting(self, entry):
        """A D17 line's Try again (R82 §2): that meeting only, while still that call.

        It repeats the Record it retries (start_one: busy never falls back,
        another rejection falls back into that meeting's own folder). It never
        starts a native recording or shows the banner.
        """
        from . import browser_service

        if self._record_start_future is not None or self._quitting:
            return
        self.discard_test_recording()
        self._record_start_generation += 1
        generation = self._record_start_generation
        group = self._record_start_group = str(uuid4())
        only = dict(id=entry["id"], callGeneration=entry.get("callGeneration"))
        self.hold()

        def start():
            target = browser_service.ensure_service()
            reply = browser_service.request("start-all", path=target, groupId=group, only=only)
            return reply

        self._record_start_future = self._record_start_executor.submit(start)
        self._record_start_future.add_done_callback(
            lambda future: GLib.idle_add(self._recordings_started, future, generation, entry)
        )
        self._native_changed()

    @staticmethod
    def failure_entry(failure):
        """A D17 line: the meeting, its call, its title and its first refusal's caption."""
        from .refusals import CAPTIONS

        refusals = failure.get("refusals") if isinstance(failure.get("refusals"), list) else []
        first = refusals[0] if refusals and isinstance(refusals[0], dict) else {}
        title = failure.get("title")
        return dict(
            id=failure.get("id"),
            callGeneration=failure.get("callGeneration"),
            title=title.strip() if isinstance(title, str) and title.strip() else None,
            caption=CAPTIONS.get(first.get("detail")),
        )

    def _prune_recording_failures(self, snapshot):
        """A D17 line stays until its call records, leaves the snapshot or changes call."""
        meetings = {m.get("id"): m for m in snapshot.get("meetings", []) if isinstance(m, dict)}
        self.recording_failures = [
            entry
            for entry in self.recording_failures
            if entry["id"] in meetings
            and meetings[entry["id"]].get("callGeneration") == entry.get("callGeneration")
            and not meetings[entry["id"]].get("recording")
        ]

    def _recordings_started(self, future, generation, retried=None):
        """start-all's reply: what started and what failed. The state itself
        arrives through BrowserWatch's pushes."""
        self._record_start_future = None
        self._record_start_group = None
        try:
            snapshot = future.result()
            if (
                generation != self._record_start_generation
                or self._quitting
                or self._capture_exiting
                or snapshot.get("cancelled")
            ):
                return False
            if retried is not None:
                # A D17 retry: a new failure replaces its line; success or a gone
                # call clears it (pruning); attempted 0 keeps it.
                failed = next((f for f in snapshot.get("failures", []) if f.get("id") == retried["id"]), None)
                if failed is not None:
                    replaced = self.failure_entry(failed)
                    self.recording_failures = [
                        replaced if entry["id"] == retried["id"] else entry for entry in self.recording_failures
                    ]
                self._native_changed()
                return False
            active = [s for s in snapshot.get("statuses", []) if s.get("recording") and isinstance(s.get("path"), str)]
            calls = [m for m in snapshot.get("meetings", []) if m.get("sourceCount", 0) > 0]
            # No browser meeting to record: a native Record. A meeting whose
            # Start failed (even if its browser then went away) shows the banner.
            if not calls and not active and not snapshot.get("failures"):
                self.start_native()
            elif snapshot.get("failures") and active:
                # D17 partial start (R82 §2): one line per failed meeting, never raw text.
                self.recording_failures = [self.failure_entry(failure) for failure in snapshot["failures"]]
            elif snapshot.get("failures"):
                from .refusals import banner

                # Nothing opened (D58): the start banner, with the first failure's refusals,
                # and every distinct caption of the meetings that failed (R82 decision 6).
                lists = [f.get("refusals") if isinstance(f.get("refusals"), list) else [] for f in snapshot["failures"]]
                self.recording_failure = banner(*lists)
            elif snapshot.get("skipped") and not snapshot.get("attempted"):
                from .installed_build import lifecycle_log
                from .refusals import banner, entry

                # The broker started nothing because every call already
                # records: say so, never a Record that silently does nothing.
                lifecycle_log(
                    "Record started nothing: %s",
                    ", ".join(f"{s.get('id')} ({s.get('reason')})" for s in snapshot["skipped"]),
                )
                self.recording_failure = banner([entry(0, "browser", "startFailed", detail="busy")])
            elif active and any(w.get_visible() for w in self.get_windows()):
                self._pending_recording = active[0]["path"]
            self._native_changed()
            self._show_pending_recording()
        except CancelledError:
            pass
        except (OSError, ValueError, TimeoutError) as error:
            if generation == self._record_start_generation and not self._quitting:
                from .refusals import banner

                LOG.warning("Could not start recording: %s", error)
                if retried is None:  # A D17 retry keeps its line and never shows the banner.
                    self.recording_failure = banner([])
                self._native_changed()
        finally:
            self.release()
        return False

    def start_native(self, *, test=False):
        from .native_recorder import NativeRecorder

        self.discard_test_recording()  # Also the native fallback and direct callers.
        recorder = NativeRecorder()
        self.native_captures[str(uuid4())] = recorder
        self._last_native = recorder
        recorder.connect("started", self._native_started)
        recorder.connect("finished", self._native_finished)
        recorder.connect("error", self._native_error)
        recorder.connect("changed", self._native_changed)
        self.recording_error = None
        self.recording_failure = None
        for window in self.get_windows():
            player = getattr(window, "player", None)
            if player is not None and player.playing:
                player.pause()
        if not self._native_held:
            self.hold()
            self._native_held = True
        recorder.start(test=test)

    def change_recording_sources(self, meeting, me, others, *, retry=False):
        from . import browser_service

        key = str(meeting.directory)
        if self._quitting or self._capture_exiting or key in self._source_changes:
            raise ValueError("A source change is not available")
        native = self.native_recorder_for(meeting.directory)
        previous_me = self.comfort.sources(meeting).me
        self.hold()
        try:
            future = (
                native.select(me, others)
                if native
                else self._record_start_executor.submit(
                    browser_service.request,
                    "selection",
                    directory=key,
                    me=me,
                    others=others,
                    # R82 1c: Try again on a side refused at start; no selection event.
                    **({"retry": True} if retry else {}),
                )
            )
        except Exception:
            self.release()
            raise
        self._source_changes[key] = future
        future.add_done_callback(lambda f: GLib.idle_add(self._recording_sources_changed, key, f, previous_me))
        self._native_changed()
        return future

    def _recording_sources_changed(self, key, future, previous_me):
        self._source_changes.pop(key, None)
        try:
            from .session_events import source_state

            result = future.result()
            current = source_state(result["events"]) if isinstance(result, dict) else result
            if current.me != previous_me:
                # A rapid browser off/on can finish before the next inventory
                # poll observes the off state. Start a new 20-second silence
                # interval from the acknowledged microphone choice anyway.
                self.comfort.clocks.pop(Path(key).name, None)
        except Exception as error:
            LOG.warning("Could not change recording sources: %s", error)
        finally:
            self.release()
        for window in self.get_windows():
            if getattr(window, "monitor", None) is not None and not window.monitor._closed:
                window.monitor.refresh({Path(key)})
        self._native_changed()
        return False

    def _native_started(self, _recorder, path):
        self._pending_recording = path
        if not self._recording_cookie:
            self._recording_cookie = self.inhibit(
                self.get_active_window(), Gtk.ApplicationInhibitFlags.SUSPEND, _("Recording a meeting")
            )
        self._native_changed()
        self._show_pending_recording()

    def _show_pending_recording(self):
        """A Library may already have scanned the recording while its sides opened
        (R79 §1): open it now, or rescan so the next snapshot opens it."""
        for window in self.get_windows():
            if self._pending_recording is None:
                return
            if not hasattr(window, "open_pending_recording") or window.open_pending_recording():
                continue
            if getattr(window, "monitor", None) is not None and not window.monitor._closed:
                window.monitor.refresh_now()

    def _native_changed(self, *_):
        # Automatic, extension and fallback starts arrive here as snapshots.
        if self.recording_active():
            self.discard_test_recording()
        for recorder in tuple(self.native_captures.values()) + ((self._last_native,) if self._last_native else ()):
            if recorder.session:
                self._permission_sources.update(
                    t["kind"]
                    for t in tuple(recorder.session.manifest["tracks"])
                    if t["kind"] in ("microphone", "system") and t["frames"] > 0
                )
        if self.record_first:
            self.record_first.refresh_permissions()
            self.record_first.refresh_test()
        if self.settings_dialog and not self.settings_dialog.closed:
            self.settings_dialog.refresh_test()
        if self.comfort:
            self.comfort.native_level()
            if self.comfort.notification_visible:
                self.comfort.refresh_background()
        self.windowless_background.refresh()
        sync_follower = getattr(self, "_sync_live_follower", None)
        if callable(sync_follower):
            sync_follower()
        for window in self.get_windows():
            if hasattr(window, "capture_changed"):
                window.capture_changed()
        if self.build_refresh:
            self.build_refresh.capture_changed()

    def _release_native(self):
        from .capture_guard import recorder_busy

        if any(recorder_busy(r) for r in self.native_captures.values()):
            return
        if self._recording_cookie:
            self.uninhibit(self._recording_cookie)
            self._recording_cookie = 0
        if self._native_held:
            self._native_held = False
            self.release()

    def _native_finished(self, _recorder, _path):
        self.native_captures = {key: r for key, r in self.native_captures.items() if r is not _recorder}
        self._last_native = _recorder
        self._notify_shortcut_saved(_path)
        _recorder.close()
        if self.build_refresh:
            GLib.idle_add(lambda: self.build_refresh.check() or False)
        if self._pending_recording == _path:
            self._pending_recording = None
        if (
            _auto_write_enabled(self)
            and not self._quitting
            and not self._capture_exiting
            and _recorder.session is not None
            and any(track["frames"] > 0 for track in _recorder.session.manifest["tracks"])
        ):
            self.write_down(_path, resume=True)
        self._release_native()
        self._native_changed()

    def _native_error(self, _recorder, message):
        publication_error = getattr(_recorder, "publication_error", None)
        recovery = getattr(self, "library_recovery", None)
        if publication_error is not None and recovery is not None:
            recovery.report(_recorder.session.directory, publication_error)
        elif getattr(_recorder, "_discard", False):
            from .refusals import banner

            # Nothing opened (D58): the start banner, with the refusals.
            self.recording_failure = banner(_recorder.refusals)
        else:
            self.recording_error = message
        if not _recorder.pipeline and not _recorder.starting:
            self._release_native()
        self._native_changed()

    def stop_native(self, *_, directory=None):
        from pathlib import Path

        for recorder in tuple(self.native_captures.values()):
            if (
                directory is None
                or recorder.session
                and recorder.session.directory.resolve() == Path(directory).resolve()
            ):
                recorder.stop()

    def stop_browser_recordings(self, directory=None, *, reason="user"):
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path

        from .capture_guard import stop_browser_captures

        key = str(Path(directory).resolve()) if directory is not None else None
        if not hasattr(self, "_browser_stop_repeats"):
            self._browser_stop_repeats = {}
        if None in self._browser_stops or key in self._browser_stops:
            pending = None if None in self._browser_stops else key
            # The broker may already have stopped the old capture while its
            # reply/publication is still pending on GTK. Preserve a later user
            # Stop: a new automatic capture can exist before delivery finishes.
            self._browser_stop_repeats.setdefault(pending, {})[key] = (directory, reason)
            return
        self._browser_stops.add(key)
        self.hold()
        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(
            stop_browser_captures,
            directory,
            reason=reason,
            cancel_groups=[self._record_start_group] if self._record_start_group and directory is None else [],
        )

        def done(result):
            executor.shutdown(wait=False)

            def delivered():
                try:
                    paths = result.result()
                    self._browser_stopped.update(path for path in paths if isinstance(path, str))
                    self._prune_browser_stopped(self._browser_snapshot)
                    for path in paths:
                        self._notify_shortcut_saved(path)
                    if _auto_write_enabled(self):
                        for path in paths:
                            self.write_down(path, resume=True)
                except (OSError, ValueError) as error:
                    self.recording_error = str(error)
                finally:
                    self._browser_stops.discard(key)
                    repeats = self._browser_stop_repeats.pop(key, {})
                    for repeated_directory, repeated_reason in repeats.values():
                        self.stop_browser_recordings(repeated_directory, reason=repeated_reason)
                    self.release()
                self._native_changed()
                if self.build_refresh:
                    self.build_refresh.check()
                return False

            GLib.idle_add(delivered)

        future.add_done_callback(done)
        self._native_changed()

    def _notify_shortcut_saved(self, directory):
        from pathlib import Path

        key = str(Path(directory).resolve())
        if key in self._shortcut_saved_pending:
            self._shortcut_saved_pending.remove(key)
            self.comfort.saved_notification(directory)

    @staticmethod
    def _writing_unavailable():
        from .transcription import unavailable_reason

        reason = unavailable_reason()
        if reason:
            # The action is hidden; this is the only place the reason shows.
            LOG.warning("Writing down is not available on this computer: %s", reason)
        return reason

    @property
    def writing_available(self):
        """Whether to offer "Write it down" and "Try again" at all."""
        return self.writing_unavailable is None

    def _effective_transcription_mode(self):
        from .transcription import resolve_transcription_mode

        return resolve_transcription_mode(self)

    def _sync_live_follower(self, *, saving=()):
        if (
            not getattr(self, "transcription_enabled", False)
            or getattr(self, "_quitting", False)
            or getattr(self, "_capture_exiting", False)
        ):
            return
        from .transcription import TranscriptionMode

        mode = (
            self._effective_transcription_mode()
            if hasattr(self, "_effective_transcription_mode")
            else ZirmetoApplication._effective_transcription_mode(self)
        )
        if mode is not TranscriptionMode.TRANSCRIBE_WHILE_RECORDING:
            return
        recording_dirs, capture_saving = (
            self.follower_capture_directories()
            if hasattr(self, "follower_capture_directories")
            else ZirmetoApplication.follower_capture_directories(self)
        )
        observed_saving = getattr(self, "_observed_saving_directories", ())
        active_saving = [*capture_saving, *observed_saving, *saving]
        if recording_dirs or active_saving:
            self._ensure_transcriber().sync_recordings(recording_dirs, saving=active_saving)
            return
        transcriber = getattr(self, "transcriber", None)
        if transcriber is not None and hasattr(transcriber, "sync_recordings"):
            transcriber.sync_recordings([], saving=[])

    def _drop_observed_saving(self, directory):
        observed = getattr(self, "_observed_saving_directories", ())
        if not observed:
            return
        target = Path(directory).absolute()
        self._observed_saving_directories = tuple(p for p in observed if Path(p).absolute() != target)

    def _on_publish_started(self, directory):
        if self._quitting or self._capture_exiting or not getattr(self, "transcription_enabled", False):
            return
        from .transcription import TranscriptionMode

        if self._effective_transcription_mode() is not TranscriptionMode.TRANSCRIBE_WHILE_RECORDING:
            return
        transcriber = self.transcriber
        if transcriber is not None:
            recording_dirs, capture_saving = (
                self.follower_capture_directories()
                if hasattr(self, "follower_capture_directories")
                else ZirmetoApplication.follower_capture_directories(self)
            )
            observed_saving = getattr(self, "_observed_saving_directories", ())
            transcriber.sync_recordings(recording_dirs, saving=[*capture_saving, *observed_saving, directory])

    def _on_publish_failed(self, directory):
        if hasattr(GLib, "idle_add"):
            GLib.idle_add(lambda: (ZirmetoApplication._drop_observed_saving(self, directory), False)[1])
        else:
            ZirmetoApplication._drop_observed_saving(self, directory)
        transcriber = getattr(self, "transcriber", None)
        if transcriber is not None and hasattr(transcriber, "release_failed_publication"):
            transcriber.release_failed_publication(directory)

    def _on_recovery_result(self, directory, error, *, transcript_status=None):
        if error is not None:
            ZirmetoApplication._drop_observed_saving(self, directory)
            transcriber = getattr(self, "transcriber", None)
            if transcriber is not None and hasattr(transcriber, "release_failed_publication"):
                transcriber.release_failed_publication(directory)
            if hasattr(self, "_sync_live_follower"):
                self._sync_live_follower()
            else:
                ZirmetoApplication._sync_live_follower(self)
            return
        explicit_intent = transcript_status in ("queued", "running")
        should_enqueue = bool(getattr(self, "transcription_enabled", False)) and (
            explicit_intent or _auto_write_enabled(self)
        )
        if (
            should_enqueue
            and not self._quitting
            and not self._capture_exiting
            and not (
                self.transcription_stopping(directory)
                if hasattr(self, "transcription_stopping")
                else ZirmetoApplication.transcription_stopping(self, directory)
            )
        ):
            self.write_down(directory, resume=True)
        ZirmetoApplication._drop_observed_saving(self, directory)
        if hasattr(self, "_sync_live_follower"):
            self._sync_live_follower()
        else:
            ZirmetoApplication._sync_live_follower(self)

    def _ensure_transcriber(self):
        import threading

        from . import library_publication
        from .transcription import TranscriptionQueue

        if self.speech_models and self.recording_settings.get_boolean("transcript-style-upgrade"):
            self._style_notice(self.speech_models.snapshot()["selected"], background=True)
        if self.transcriber is None:
            generation = self._transcription_generation
            progress_lock = threading.Lock()
            progress_queued = [False]

            def changed(_directory):
                GLib.idle_add(self._transcription_changed)

            def finished(_directory):
                GLib.idle_add(self._transcription_finished, generation)

            def progress_changed(_directory):
                with progress_lock:
                    if progress_queued[0]:
                        return
                    progress_queued[0] = True

                def deliver():
                    with progress_lock:
                        progress_queued[0] = False
                    return self._transcription_progress_changed(generation)

                GLib.idle_add(deliver)

            live_lock = threading.Lock()
            live_queued = [False]

            def live_changed(_directory):
                # D-1283: the follower thread reports each new live line; GTK reads them in one batch.
                with live_lock:
                    if live_queued[0]:
                        return
                    live_queued[0] = True

                def deliver_live():
                    with live_lock:
                        live_queued[0] = False
                    return self._live_transcript_changed(generation)

                GLib.idle_add(deliver_live)

            from .live_resources import LiveTranscriptionGate

            self.transcriber = TranscriptionQueue(
                changed,
                finished,
                models=self.speech_models,
                style_preference=lambda: self.recording_settings.get_string("transcript-style"),
                diarization_models=self.diarization_models,
                voice_models=self.voice_models,
                voice_store=self.voice_store,
                recordings=self.live_recording_directories,
                completed=lambda model: GLib.idle_add(self._model_completed, model),
                transcribed=lambda path: (
                    GLib.idle_add(self._queue_summary, generation, path) if getattr(self, "summaries", None) else None
                ),
                progress_changed=progress_changed,
                mode=self._effective_transcription_mode(),
                resource_gate=LiveTranscriptionGate(),
                live_changed=live_changed,
            )
            library_publication.register_publish_observer(self._on_publish_started, failed=self._on_publish_failed)
        return self.transcriber

    def transcription_progress(self, meeting):
        transcriber = getattr(self, "transcriber", None)
        if transcriber is None or not hasattr(transcriber, "progress_for"):
            return None
        return transcriber.progress_for(getattr(meeting, "directory", meeting))

    def _live_transcript_changed(self, generation):
        if self._quitting or generation != self._transcription_generation:
            return False
        for window in self.get_windows():
            for page in (getattr(window, "recording_page", None), getattr(window, "meeting_page", None)):
                if page is not None and not getattr(page, "_closed", False) and hasattr(page, "refresh_live"):
                    page.refresh_live()
        return False

    def _transcription_progress_changed(self, generation):
        if self._quitting or generation != self._transcription_generation:
            return False
        for window in self.get_windows():
            page = getattr(window, "meeting_page", None)
            if (
                page is not None
                and not getattr(page, "_closed", False)
                and hasattr(page, "refresh_transcription_progress")
            ):
                page.refresh_transcription_progress()
        return False

    def live_recording_directories(self):
        """Library folders of native and browser captures running now (G14 disk budget).

        The transcription thread calls this. It reads only the capture registry
        and the broker snapshot, which this thread replaces rather than edits.
        """
        from .capture_guard import browser_capture_busy, recorder_busy

        folders = []
        for recorder in tuple(self.native_captures.values()):
            session = getattr(recorder, "session", None)
            if recorder_busy(recorder) and session is not None:
                folders.append(str(session.directory))
        for status in self._browser_snapshot.get("statuses", ()):
            if browser_capture_busy(status) and isinstance(status.get("path"), str):
                folders.append(status["path"])
        return folders

    def follower_capture_directories(self):
        """Return (actively_recording_dirs, saving_dirs) for live-first follower scheduling."""
        from .capture_guard import browser_capture_busy, recorder_busy, recorder_stopping

        recording, saving = [], []
        for recorder in tuple(getattr(self, "native_captures", {}).values()):
            session = getattr(recorder, "session", None)
            if session is None:
                continue
            if not recorder_busy(recorder):
                if (
                    not getattr(recorder, "discarded", False)
                    and not getattr(recorder, "_discard", False)
                    and getattr(recorder, "publication_error", None) is None
                ):
                    saving.append(str(session.directory))
                continue
            if recorder_stopping(recorder) or getattr(session, "finished", False):
                saving.append(str(session.directory))
            else:
                recording.append(str(session.directory))
        for status in getattr(self, "_browser_snapshot", {}).get("statuses", ()):
            if not browser_capture_busy(status) or not isinstance(status.get("path"), str):
                continue
            if status.get("stopping") or not status.get("recording"):
                saving.append(status["path"])
            else:
                recording.append(status["path"])
        return recording, saving

    def recompute_voices(self, directory, affected):
        if self._quitting or self._capture_exiting or self.meeting_trash.hides(directory):
            return

        def failed(_error):
            def show():
                from .strings import text

                for window in self.get_windows():
                    if hasattr(window, "toasts"):
                        toast = Adw.Toast(
                            title=GLib.markup_escape_text(text("savedVoices.changeFailed")),
                            button_label=text("common.tryAgain"),
                        )
                        toast.connect("button-clicked", lambda *_: self.recompute_voices(directory, affected))
                        window.toasts.add_toast(toast)
                return False

            GLib.idle_add(show)

        queue = self._ensure_transcriber()
        if queue.recompute_voices(directory, affected, failed):
            self._transcription_holds += 1
            self.hold()

    @staticmethod
    def _stop_key(meeting):
        return str(Path(getattr(meeting, "directory", meeting)).absolute())

    def transcription_stopping(self, meeting):
        stops = getattr(self, "_transcription_stops", None)
        if not stops:
            return False
        key = ZirmetoApplication._stop_key(meeting)
        if key in stops:
            return True
        transcriber = getattr(self, "transcriber", None)
        if transcriber is not None and hasattr(transcriber, "stopping_meeting"):
            return transcriber.stopping_meeting(Path(key))
        return False

    def _refresh_transcription_controls(self):
        for window in self.get_windows():
            if hasattr(window, "_updated"):
                snapshot = getattr(window, "_source_snapshot", None) or getattr(window, "snapshot", None)
                if snapshot is not None:
                    window._updated(snapshot)

    def stop_transcription(self, meeting):
        if self._quitting or self._capture_exiting:
            return
        directory = getattr(meeting, "directory", meeting)
        if self.meeting_trash.hides(directory):
            return
        stops = getattr(self, "_transcription_stops", None)
        if stops is None:
            stops = self._transcription_stops = set()
        key = ZirmetoApplication._stop_key(directory)
        if key in stops:
            return
        stops.add(key)
        ZirmetoApplication._refresh_transcription_controls(self)
        generation = self._transcription_generation
        queue = self._ensure_transcriber()

        def finished():
            def complete():
                stops.discard(key)
                if generation == self._transcription_generation:
                    ZirmetoApplication._refresh_transcription_controls(self)
                    if self._transcription_holds:
                        self._transcription_holds -= 1
                        self.release()
                return False

            GLib.idle_add(complete)

        if queue.stop(directory, done=finished):
            self._transcription_holds += 1
            self.hold()
        else:
            stops.discard(key)
            ZirmetoApplication._refresh_transcription_controls(self)

    def write_down(self, meeting, *, resume=False):
        if self._quitting or self._capture_exiting:
            return
        directory = getattr(meeting, "directory", meeting)
        stopping = (
            self.transcription_stopping(directory)
            if hasattr(self, "transcription_stopping")
            else ZirmetoApplication.transcription_stopping(self, directory)
        )
        if self.meeting_trash.hides(directory) or stopping:
            return
        self._ensure_transcriber()
        if self.transcriber.enqueue(directory, resume=resume):
            self._transcription_holds += 1
            self.hold()

    def _load_voices(self):
        try:
            self.voice_store.refresh()
        except (OSError, ValueError):
            LOG.exception("Could not load private saved voices")
        try:
            from .voice_enroll import sweep

            sweep()  # A crash can leave a guided voice sample behind (D-977).
        except (OSError, ValueError):
            LOG.exception("Could not remove a left-behind voice sample")

    def _voices_changed(self):
        if self.settings_dialog and not self.settings_dialog.closed:
            self.settings_dialog.render_voices()
        matches = self.voice_store.match_signature()
        if matches != self._voice_matches:
            self._voice_matches = matches
            self._transcription_changed()
        return False

    def recognition_ready(self):
        """Both optional models are On, so new meetings name saved voices (D25 §3)."""
        return bool(
            self.diarization_models
            and self.voice_models
            and self.diarization_models.snapshot().get("ready")
            and self.voice_models.snapshot().get("ready")
        )

    def answer_voice_setup(self, enable):
        """D-977 one-question voice setup: `Remember voices` asks for both optional models.

        Downloads still only start because the person asked (HARMONY §12): this
        answer is that request. Tell speakers apart comes first; Recognise saved
        voices follows once it is On. `Not now` downloads nothing; the Settings
        rows stay the way to turn recognition on later.
        """
        self.recording_settings.set_string("voice-setup", "enabled" if enable else "declined")
        # D103 §3: the answer is also the default of `Remember this voice`.
        self.recording_settings.set_boolean("remember-voices", bool(enable))
        if enable:
            self.voice_setup.begin(self.diarization_models, self.voice_models)
        else:
            self.voice_setup.end()

    def offer_voice_question(self, page):
        """D103 §3 (L-60): `Recognise people you name?` once, over the open meeting `page`."""
        from .voice_enroll import voice_question_due

        if not self.voice_question_enabled or self.voice_question is not None:
            return False
        meeting = page.meeting
        if not voice_question_due(
            self.recording_settings.get_string("voice-setup"),
            engine=self.diarization_models is not None and self.voice_models is not None,
            speakers=len(meeting.speakers),
            editable=bool(meeting.metadata_editable),
            transcribing=meeting.transcript in ("queued", "running"),
        ):
            return False
        window = page.window
        if not page.get_mapped() or window.get_visible_dialog() is not None:
            return False
        from .voice_question import VoiceQuestion

        self.voice_question = VoiceQuestion(self)
        self.voice_question.present(window)
        return True

    def close_voice_question(self):
        """Preferences answered the voices question: close it so it cannot answer again."""
        dialog, self.voice_question = self.voice_question, None
        if dialog is not None:
            dialog.dismiss()

    def _voice_question_closed(self, dialog):
        if self.voice_question is dialog:
            self.voice_question = None

    def _advance_voice_setup(self):
        self.voice_setup.advance(self.diarization_models, self.voice_models)

    def _embedding_changed(self):
        if self.settings_dialog and not self.settings_dialog.closed:
            self.settings_dialog.render_embedding()
        installed = self.embedding_models.snapshot()["downloaded"]
        if installed != self._embedding_installed:
            self._embedding_installed = installed
            for window in self.get_windows():
                if page := getattr(window, "search_page", None):
                    page.request()
        return False

    def _models_changed(self):
        self._advance_voice_setup()
        self._model_notices()
        if self.transcriber is not None:
            self.transcriber.model_changed()
        if self.settings_dialog and not self.settings_dialog.closed:
            self.settings_dialog.render_models()
        if self.voice_backfill:
            self.voice_backfill.models_changed()
        self._refresh_speaker_dialogs()
        return False

    def _model_completed(self, model):
        if model == "whistle":
            self.recording_settings.set_boolean("whistle-transcribed", True)
            if self.speech_models:
                self.speech_models.refresh_suggestion()
            self._model_notices()
        return False

    def _style_notice(self, selected, *, background=False):
        from . import cohere_model
        from .strings import text

        settings = self.recording_settings
        if (
            selected != cohere_model.MODEL_ID
            or not settings.get_boolean("transcript-style-upgrade")
            or settings.get_user_value("transcript-style") is not None
        ):
            return
        window = self.get_active_window()
        message = text("settings.transcriptStyle.upgrade")
        if window and window.get_visible() and hasattr(window, "toasts"):
            window.toasts.add_toast(Adw.Toast(title=message, timeout=12))
        elif background:
            notice = Gio.Notification.new(text("settings.transcriptStyle"))
            notice.set_body(message)
            self.send_notification("transcript-style", notice)
        else:
            return
        settings.set_boolean("transcript-style-upgrade", False)

    def _model_notices(self):
        from .parakeet_model import MODEL_ID
        from .parakeet_suggestion import offer
        from .strings import text

        models = self.speech_models
        if models is None:
            return
        state = models.snapshot()
        settings = self.recording_settings
        window = self.get_active_window()
        if window is None or not window.get_visible() or not hasattr(window, "parakeet_suggestion"):
            return
        self._style_notice(state["selected"])
        if (
            state.get("downloaded")
            and state["selected"] == MODEL_ID
            and not settings.get_boolean("parakeet-default-announced")
        ):
            window.toasts.add_toast(Adw.Toast(title=text("models.parakeetUltra.nowDefault")))
            settings.set_boolean("parakeet-default-announced", True)
        showing = window.parakeet_suggestion.get_visible()
        eligible = offer(state, settings.get_boolean("parakeet-suggestion-dismissed"))
        if (
            eligible
            and settings.get_boolean("whistle-transcribed")
            and (showing or not settings.get_boolean("parakeet-suggestion-shown"))
        ):
            window.parakeet_suggestion.set_visible(True)
            settings.set_boolean("parakeet-suggestion-shown", True)
        elif not eligible:
            window.parakeet_suggestion.set_visible(False)

    def _refresh_speaker_dialogs(self):
        for window in self.get_windows():
            page = getattr(window, "meeting_page", None)
            dialog = getattr(page, "speakers_dialog", None)
            if dialog is not None and not dialog.closed:
                dialog.refresh_voices()

    def _transcription_changed(self):
        if self.build_refresh:
            self.build_refresh.capture_changed()
        self._refresh_speaker_dialogs()
        for window in self.get_windows():
            if hasattr(window, "monitor"):
                window.monitor.refresh()
        return False

    def _queue_summary(self, generation, path):
        if generation == self._transcription_generation and not self._quitting:
            self._summary_pending.add(path)

    def _summary_changed(self):
        if not self._quitting:
            for window in self.get_windows():
                page = getattr(window, "meeting_page", None)
                if page and page.summary_panel:
                    page.summary_panel.refresh()
                if hasattr(window, "monitor"):
                    window.monitor.refresh()

    def _transcription_finished(self, generation):
        if generation != self._transcription_generation:
            return False
        self._transcription_changed()
        held = bool(self._transcription_holds)
        if held:
            self._transcription_holds -= 1
        if not self._transcription_holds and getattr(self, "summaries", None):
            while self._summary_pending:
                self.summaries.start(self._summary_pending.pop(), automatic=True)
        if held:
            self.release()
        return False

    def observe_library(self, snapshot, previous):
        if snapshot.unavailable:
            return  # An unreadable Library is not evidence that meetings left it.
        if self.voice_backfill:
            self.voice_backfill.observe(snapshot)
        keys = frozenset(m.directory.name for m in snapshot.meetings)
        if keys != self._voice_library_keys:
            for window in self.get_windows():
                if hasattr(window, "monitor") and not window.monitor._closed:
                    window.monitor._executor.submit(self.voice_store.sync_library, keys)
                    self._voice_library_keys = keys
                    break
        if self.settings_dialog and not self.settings_dialog.closed and self.settings_dialog.saved_voices_page:
            self.settings_dialog.saved_voices_page.refresh()
        if not self.transcription_enabled:
            self._observed_saving_directories = ()
            return
        from .transcription import TranscriptionMode, should_auto_write

        mode = (
            self._effective_transcription_mode()
            if hasattr(self, "_effective_transcription_mode")
            else ZirmetoApplication._effective_transcription_mode(self)
        )
        for meeting in snapshot.meetings:
            managed = meeting.directory.parent.name == "sessions" and meeting.directory.parent.parent.name == META
            if managed and meeting.published_file is None:
                continue  # Keep queued intent, but wait for publication before committing metadata.
            if (
                (
                    previous is None
                    or meeting.key not in previous
                    or previous[meeting.key][0] in ("recording", "saving")
                    or len(previous[meeting.key]) > 2
                    and not previous[meeting.key][2]
                    and meeting.published_file is not None
                )
                and meeting.lifecycle == "saved"
                and meeting.transcript in ("queued", "running")
                and not (
                    self.transcription_stopping(meeting)
                    if hasattr(self, "transcription_stopping")
                    else ZirmetoApplication.transcription_stopping(self, meeting)
                )
            ):
                self.write_down(meeting, resume=True)
            elif should_auto_write(meeting, previous, mode):
                self.write_down(meeting)

        if mode is TranscriptionMode.TRANSCRIBE_WHILE_RECORDING:
            saving_dirs = [
                m.directory
                for m in snapshot.meetings
                if m.directory.parent.name == "sessions"
                and m.directory.parent.parent.name == META
                and m.published_file is None
                and m.lifecycle == "saving"
                and m.capture_state in ("completed", "interrupted")
                and m.transcript in ("none", "queued", "running")
            ]
            self._observed_saving_directories = tuple(str(d) for d in saving_dirs)
            if hasattr(self, "_sync_live_follower"):
                self._sync_live_follower(saving=saving_dirs)
            else:
                ZirmetoApplication._sync_live_follower(self, saving=saving_dirs)
        else:
            self._observed_saving_directories = ()

    def discard_meeting_paths(self, directory):
        """No completed recorder or hidden-window callback may re-save a trashed path."""
        directory = Path(directory)
        path = str(directory)
        ZirmetoApplication._drop_observed_saving(self, directory)
        if self._pending_recording == path:
            self._pending_recording = None
        # The broker still lists this save. Keep its seen marker across Trash and Undo.
        self.withdraw_notification("stopped-" + directory.name)
        if hasattr(self, "_capture_paths"):
            self._capture_paths.discard(path)
        for field in ("recordings", "statuses"):
            self._browser_snapshot[field] = [v for v in self._browser_snapshot.get(field, []) if v.get("path") != path]
        for key, recorder in list(self.native_captures.items()):
            if recorder.session and recorder.session.directory == directory:
                self.native_captures.pop(key, None)
                if self._last_native is recorder:
                    self._last_native = None
        if self.comfort:
            self.comfort.discard_meeting(directory)
        transcriber = getattr(self, "transcriber", None)
        if transcriber is not None and hasattr(transcriber, "release_failed_publication"):
            transcriber.release_failed_publication(directory)
        for window in self.get_windows():
            activity = getattr(window, "_activity_source", None)
            if activity is not None:
                for key, value in list(getattr(activity, "paths", {}).items()):
                    if value == path:
                        activity.paths.pop(key, None)
                        activity.snapshot.pop(key, None)
            if getattr(window, "_pending_recording", None) == path:
                window._pending_recording = None
            if hasattr(window, "_browser_snapshot"):
                for field in ("recordings", "statuses"):
                    window._browser_snapshot[field] = [
                        v for v in window._browser_snapshot.get(field, []) if v.get("path") != path
                    ]

    def observe_automatic_recordings(self, snapshot):
        """Every automatic start shows a notification with Stop and Discard
        (calls-v2 false starts); it goes when that recording ends."""
        from .strings import text

        live = {
            s["path"]: s
            for s in snapshot.get("statuses", [])
            if s.get("automatic") and s.get("recording") and isinstance(s.get("path"), str)
        }
        for path, status in live.items():
            if path not in self._automatic_notified:
                self._automatic_notified.add(path)
                notice = Gio.Notification.new(text("recording.background.notification"))
                if isinstance(status.get("title"), str) and status["title"].strip():
                    notice.set_body(status["title"].strip())
                target = GLib.Variant("s", path)
                notice.set_default_action("app.open-recording")
                notice.add_button_with_target(text("common.stop"), "app.stop-browser-recording", target)
                notice.add_button_with_target(text("common.moveToTrash"), "app.discard-browser-recording", target)
                self.send_notification("automatic-" + Path(path).name, notice)
        for path in self._automatic_notified - live.keys():
            self._automatic_notified.discard(path)
            self.withdraw_notification("automatic-" + Path(path).name)

    def on_stop_browser_recording(self, _action, path):
        self.stop_browser_recordings(path.get_string())

    def on_discard_browser_recording(self, _action, path):
        """Stop (if it still runs) and move to the Trash: the service marks it, and
        observe_browser_recordings trashes it when it is saved."""
        from . import browser_service

        directory = path.get_string()

        def discard():
            browser_service.request("discard", directory=directory)

        self._record_start_executor.submit(discard)

    def discard_browser_recording(self, path):
        """The service discarded this recording (a false start, or the user's
        Discard): it goes to the Library trash, with its call history."""
        if path in self._discarded_paths:
            return
        self._discarded_paths.add(path)
        self.meeting_trash.discard_recording(path)

    def observe_browser_recordings(self, snapshot, previous):
        for recording in snapshot.get("recordings", []):
            if recording.get("discard") and isinstance(recording.get("path"), str):
                self.discard_browser_recording(recording["path"])
        if previous is None:
            return
        for recording in snapshot.get("recordings", []):
            path = recording.get("path")
            if isinstance(path, str) and path not in previous and not recording.get("discard"):
                cause = recording.get("stopCause")
                if cause in ("pageGone", "callEnded", "tabClosed") and not self.meeting_trash.hides(path):
                    from .strings import text

                    notice = Gio.Notification.new(text("recording.stopped.title"))
                    lines = [text("recording.stopped." + cause), text("recording.stopped.saved")]
                    if cause == "pageGone":
                        lines.append(text("recording.stopped.resume"))
                        notice.add_button(text("common.record"), "app.resume-browser-recording")
                    notice.set_body("\n".join(lines))
                    target = GLib.Variant("s", path)
                    notice.set_default_action_and_target("app.show-recording", target)
                    notice.add_button_with_target(text("common.show"), "app.show-recording", target)
                    self.send_notification("stopped-" + Path(path).name, notice)
                if _auto_write_enabled(self):
                    self.write_down(path, resume=True)

    def on_stop_recording(self, *_):
        for window in self.get_windows():
            if page := getattr(window, "recording_page", None):
                page.flush_edits()
        self._record_start_generation += 1
        self.stop_native()
        # This is explicit Stop intent (including the notification). A cached
        # idle reply must not discard it while a new automatic Start arrives.
        if (
            getattr(self, "browser_watch", None) is not None
            or self.browser_capture_active()
            or self._record_start_future
        ):
            self.stop_browser_recordings()

    def on_show_recording(self, _action, path):
        self.open_in_new_window(Gio.File.new_for_path(path.get_string()))

    def on_open_recording(self, *_):
        def present():
            window = self._activate_current()
            if hasattr(window, "open_live_recording"):
                window.open_live_recording()
            if self.comfort:
                self.comfort.tick()

        if self.build_refresh:
            self.build_refresh.check(present, show=True)
        else:
            present()

    def begin_exit(self):
        self._quitting = self._exit_begun = True
        if getattr(self, "summaries", None):
            self.summaries.close()
        ZirmetoApplication._clear_startup_hooks(self)
        if self.sound_check:
            self.sound_check.shutdown()
        if self.voice_backfill:
            self.voice_backfill.close()
        if self.browser_connection:
            self.browser_connection.close()
        self._record_start_generation += 1
        if self.browser_watch:
            self.browser_watch.close()
        self.set_auto_recording_hold(False)
        self._record_start_executor.shutdown(wait=False, cancel_futures=True)
        if self.speech_models:
            self.speech_models.close()
        if self.embedding_models:
            self.embedding_models.close()
        if self.diarization_models:
            self.diarization_models.close()
        if self.voice_models:
            self.voice_models.close()
        if self.library_relocator:
            self.library_relocator.close()
        if getattr(self, "library_recovery", None):
            self.library_recovery.close()
        self._transcription_generation += 1
        if hasattr(self, "_transcription_stops"):
            self._transcription_stops.clear()
        if getattr(self, "_capture_background", False):
            self._capture_background = False
            self.release()
        if self.transcriber:
            from . import library_publication

            library_publication.unregister_publish_observer(self._on_publish_started, failed=self._on_publish_failed)
            self.transcriber.close()
            self.transcriber = None
        while self._transcription_holds:
            self._transcription_holds -= 1
            self.release()

    def window_closing(self, window):
        if not any(w is not window and w.get_visible() for w in self.get_windows()):
            self.discard_test_recording()  # The last window goes: so does its test.
        if self._closing_background_windows:
            return
        if (
            not self._auto_recording_held
            and not self._capture_background_active()
            and not any(w is not window for w in self.get_windows())
        ):
            self.begin_exit()
        elif not self._quitting:
            # Publish the indicator, background status and one-time notice once
            # GTK has hidden the window, not on the next one-second tick.
            GLib.idle_add(lambda: self.windowless_background.refresh() or GLib.SOURCE_REMOVE)

    def _capture_background_active(self):
        from .capture_guard import capture_targets

        return getattr(self, "_capture_background", False) and not self._quitting and any(capture_targets(self))

    def do_shutdown(self):
        self._clear_startup_hooks()
        if self.build_refresh:
            self.build_refresh.close()
        if self.status_notifier:
            self.status_notifier.close()
        if self._watchdog:
            self._watchdog.close()
            self._watchdog = None
        self.background_recording.close()
        if self.global_shortcut:
            self.global_shortcut.close()
        if self.comfort:
            self.comfort.close()
        self.begin_exit()
        self.meeting_trash.executor.shutdown(wait=False, cancel_futures=False)
        Adw.Application.do_shutdown(self)

    def choose_library_folder(self, parent=None):
        """Move…: pick a folder and move the Library there (Preferences › Library and the first-run pencil, D105 §4)."""
        from .library_location import primary
        from .strings import text

        chooser = Gtk.FileDialog(
            title=text("settings.library.move"), initial_folder=Gio.File.new_for_path(str(primary()))
        )

        def chosen(dialog, result):
            try:
                file = dialog.select_folder_finish(result)
            except GLib.Error:
                return
            if file.get_path():
                self.move_library(Path(file.get_path()), parent)

        chooser.select_folder(self.get_active_window(), None, chosen)

    def move_library(self, destination, parent):
        if self.meeting_trash.flush(lambda: self.move_library(destination, parent)):
            return
        from .capture_guard import capture_targets
        from .strings import text

        if any(capture_targets(self)):
            dialog = Adw.AlertDialog(heading=text("confirm.moveLibrary.title"), body=text("confirm.moveLibrary.body"))
            dialog.add_response("cancel", text("common.cancel"))
            dialog.add_response("move", text("confirm.moveLibrary.primary"))
            dialog.set_response_appearance("move", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_default_response("move")
            dialog.set_close_response("cancel")

            def response(_dialog, choice):
                self._move_confirmation = None
                if choice == "move":
                    self.library_relocator.move(destination)

            dialog.connect("response", response)
            self._move_confirmation = dialog
            dialog.present(self.get_active_window())
        else:
            self.library_relocator.move(destination)

    def on_shortcuts(self, *_args):
        window = self.get_active_window()
        if window is None or self.shortcuts_dialog is not None:
            return
        from .adw_compat import has_shortcuts_dialog

        if not has_shortcuts_dialog():
            dialog = self.shortcuts_dialog = self._legacy_shortcuts_dialog()
            dialog.connect("closed", lambda *_: setattr(self, "shortcuts_dialog", None))
            dialog.present(window)
            return
        builder = Gtk.Builder.new_from_resource(RESOURCE + "/shortcuts-dialog.ui")
        from .shortcuts_table import GROUPS, SUBTITLES, TITLES
        from .strings import text

        for name, (identifier, _items) in GROUPS.items():
            builder.get_object(name).set_title(text(identifier))
        for name, identifier in TITLES.items():
            item = builder.get_object(name)
            item.set_title(text(identifier) if identifier else _("Play or Pause"))
            if name in SUBTITLES:
                item.set_subtitle(text(SUBTITLES[name]))
        dialog = self.shortcuts_dialog = builder.get_object("shortcuts_dialog")
        dialog.connect("closed", lambda *_: setattr(self, "shortcuts_dialog", None))
        dialog.present(window)

    def _legacy_shortcuts_dialog(self):
        """The Keyboard shortcuts rows of shortcuts-dialog.ui on libadwaita < 1.8 (D-1140)."""
        from .shortcuts_table import GROUPS, SUBTITLES, TITLES, sections
        from .strings import text

        data = Gio.resources_lookup_data(RESOURCE + "/shortcuts-dialog.ui", Gio.ResourceLookupFlags.NONE)
        page = Adw.PreferencesPage()
        for section, items in sections(data.get_data().decode("utf-8")):
            group = Adw.PreferencesGroup(title=text(GROUPS[section][0]))
            for name, accelerator in items:
                identifier = TITLES[name]
                row = Adw.ActionRow(title=text(identifier) if identifier else _("Play or Pause"))
                if name in SUBTITLES:
                    row.set_subtitle(text(SUBTITLES[name]))
                keys = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
                for accel in accelerator.split():
                    keys.append(Gtk.ShortcutLabel(accelerator=accel))
                row.add_suffix(keys)
                group.add(row)
            page.add(group)
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        return Adw.Dialog(title=text("menu.keyboardShortcuts"), content_width=480, content_height=640, child=view)

    def on_trash(self, *_args):
        """☰ › Trash (HARMONY §7.1, D100): the in-app list of deleted meetings."""
        window = self.get_active_window()
        if window is None or not hasattr(window, "toasts"):
            return None
        if self.trash_dialog is not None and not self.trash_dialog.closed:
            return self.trash_dialog
        from .trash_dialog import TrashDialog

        dialog = self.trash_dialog = TrashDialog(window)
        dialog.connect("closed", lambda *_: setattr(self, "trash_dialog", None))
        dialog.present(window)
        return dialog

    def on_help(self, *_args):
        """☰ › Help (F1, D100): the offline Help view; it opens no URL."""
        window = self.get_active_window()
        if window is None or self.help_dialog is not None:
            return self.help_dialog
        from .help_dialog import HelpDialog

        dialog = self.help_dialog = HelpDialog(window)
        dialog.connect("closed", lambda *_: setattr(self, "help_dialog", None))
        dialog.present(window)
        return dialog

    def on_preferences(self, *_args):
        from .settings_dialog import SettingsDialog

        self._finish_startup()
        if self.settings_dialog is None or self.settings_dialog.closed:
            self.settings_dialog = SettingsDialog(self)
        self.settings_dialog.present(self.get_active_window())

    def on_about(self, *_args):
        from .brand_mark import ensure_about_mark_icon
        from .model_download import has_downloaded_models, legacy_model_root, model_root
        from .strings import text

        about = Adw.AboutDialog(
            application_name=text("app.name"),
            application_icon=ensure_about_mark_icon(),
            developer_name="Codemyriad",
            version=self.version,
            website="https://zirmeto.talk",
            issue_url="https://github.com/codemyriad/cassini-gnome/issues",
            developers=["Codemyriad <zirmeto@codemyriad.io>"],
            copyright="© 2026 Codemyriad OÜ",
            license_type=Gtk.License.GPL_3_0,
            comments=text("about.tagline.computer"),
        )
        # Translators: Replace "translator-credits" with your name/username, and optionally an email or URL.
        about.set_translator_credits(_("translator-credits"))
        # L-65 (D103 §6): Help opens the site in the browser; the app itself sends nothing.
        about.add_link(text("about.help"), "https://zirmeto.talk/help")

        notice = model_root() / "NOTICE.txt"
        if not notice.is_file():
            notice = legacy_model_root() / "NOTICE.txt"
        if notice.is_file() and has_downloaded_models():
            uri = notice.as_uri()
            about.add_link(text("about.modelNotices"), uri)

            def local_notice(_dialog, target):
                if target == uri:
                    Gtk.FileLauncher(file=Gio.File.new_for_path(str(notice))).launch(
                        self.get_active_window(), None, None
                    )
                    return True
                return False

            about.connect("activate-link", local_notice)
        about.present(self.get_active_window())
        return about


def main(application_id, version, profile, *, installed_build=None):
    """The application's entry point."""
    from .runtime import sanitize_accessibility_env

    sanitize_accessibility_env()
    # Otherwise --help says "Usage: python3".
    GLib.set_prgname("zirmeto")
    from .strings import text

    GLib.set_application_name(text("app.name"))
    app = ZirmetoApplication(application_id, version, profile, installed_build=installed_build)
    app._resume_background = "--zirmeto-resume-background" in sys.argv
    app._resume_automatic = "--zirmeto-resume-automatic" in sys.argv
    app._resume_writing = "--zirmeto-resume-writing" in sys.argv
    app._resume_record = "--zirmeto-resume-record" in sys.argv
    sys.argv[:] = [
        arg
        for arg in sys.argv
        if arg
        not in (
            "--zirmeto-resume-background",
            "--zirmeto-resume-automatic",
            "--zirmeto-resume-writing",
            "--zirmeto-resume-record",
        )
    ]
    return app.run(sys.argv)
