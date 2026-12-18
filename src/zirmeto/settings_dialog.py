# SPDX-License-Identifier: GPL-3.0-or-later
"""D15 native Preferences. Broker IO runs off GTK; every visible label is shared copy."""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

from gi.repository import Adw, Gio, GLib, Gtk

from . import browser_service
from .cairo_shadows import CairoShadows
from .library import library_root
from .library_location import folder_text
from .settings_map import library_usage, on_with_size
from .strings import plural, text

LOG = logging.getLogger(__name__)


def path_caption(path):
    path = Path(path)
    try:
        path = path.relative_to(Path.home())
    except ValueError:
        return str(path)
    return " › ".join(path.parts)


def first_line(widget):
    """D-1162 (L-90): a switch, radio, "Built in" or button sits in the vertical middle of its row.

    D107 §1 put them on a multi-line row's first line; Alex moved them to the middle on 25 Nov.
    """
    widget.set_valign(Gtk.Align.CENTER)
    return widget


def first_line_switch(row):
    """The switch of a multi-line Adw.SwitchRow, in the vertical middle of its row (D-1162)."""
    stack = [row]
    while stack:
        widget = stack.pop()
        if isinstance(widget, Gtk.Switch):
            first_line(widget)
            return row
        child = widget.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()
    return row


def remove_style(button, removing):
    """D117 (HARMONY §7 confirmation 6): Remove… is a flat, borderless button in dim text.

    Never suggested-action or destructive-action: deleting happens only in the confirmation.
    """
    for name in ("flat", "dim-label"):
        if removing:
            button.add_css_class(name)
        else:
            button.remove_css_class(name)
    return button


def removable(models):
    """Confirmation 6 answers the state it was opened for: a model still on disk and idle."""
    if models is None:
        return False
    state = models.snapshot()
    return bool(state["downloaded"]) and not state["downloading"] and not state["busy"]


def status_dot(connected):
    """D107 §1: the companion's status dot, green when connected, red when not set up."""
    dot = Gtk.Box(valign=Gtk.Align.CENTER, accessible_role=Gtk.AccessibleRole.PRESENTATION)
    set_dot(dot, connected)
    return dot


def set_dot(dot, connected):
    dot.set_css_classes(["status-dot", "status-dot-connected" if connected else "status-dot-off"])


def footnote(message):
    """D107 §1: a privacy footnote, one centred line with the accent lock at the foot of the page,
    as on Saved voices (D106 §5)."""
    from .first_run_hero import LineGlyph

    group = Adw.PreferencesGroup(css_classes=["preferences-footnote"])
    line = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
    line.append(LineGlyph("shield", 14, valign=Gtk.Align.CENTER, css_classes=["saved-voices-shield"]))
    label = Gtk.Label(
        label=message,
        wrap=True,
        justify=Gtk.Justification.CENTER,
        css_classes=["dim-label", "saved-voices-footnote"],
    )
    line.append(label)
    group.add(line)
    group.label = label
    return group


def caption(key):
    """D107 §1: information under the card it belongs to; cards hold only what you can act on."""
    return Gtk.Label(label=text(key), wrap=True, xalign=0, css_classes=["dim-label", "preferences-caption"])


# D107 §1: settings.browser.remove.howTo is a draft Alex has not worded yet; it is said here only,
# so it is easy to change.
REMOVE_HOW_TO = "settings.browser.remove.howTo"
# The Browser meetings note's "Set it up" link (D-1162): handled in the app, never opened as a URI.
SET_UP_LINK = "zirmeto:browser-companion"


class SettingsDialog(Adw.PreferencesDialog):
    def __init__(self, app, *, service_path=None):
        super().__init__(
            title=text("settings.title"),
            search_enabled=False,
            content_width=820,
            content_height=680,
            css_classes=["zirmeto-preferences"],
        )
        self._cairo_shadows = CairoShadows()
        self.connect("map", self._fit_switcher_tabs)
        self.inline_tabs = None
        self.connect("map", self._inline_tabs)
        self.connect("unmap", lambda *_: GLib.idle_add(self._cairo_shadows.clear))
        self.saved_voices_page = None
        self.app = app
        self.service_path = service_path
        self.closed = False
        self.removal = None  # D117: the open confirmation 6, if any.
        self.cancelled = Event()
        self._updating = False
        self._writing = False
        self._future = None
        self._queued = None
        self._snapshot = {}
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-settings")
        self.settings = app.recording_settings
        self.pages = {}
        for name, icon in [
            ("recording", "audio-input-microphone-symbolic"),
            ("transcription", "view-list-symbolic"),
            ("library", "folder-symbolic"),
            ("browserCompanion", "web-browser-symbolic"),
        ]:
            page = Adw.PreferencesPage(name=name, title=text("settings.tab." + name), icon_name=icon)
            self.pages[name] = page
            self.add(page)
        self._recording()
        self._transcription()
        self._library()
        self._browser()
        self.set_visible_page_name("recording")
        self._fit_switcher_tabs()
        self.connect("closed", self._closed)
        self.timer = GLib.timeout_add_seconds(1, self.refresh)
        # The service's state arrives as the app's BrowserWatch pushes it.
        self._unlisten = self.app.add_browser_listener(self._pushed)
        self.refresh()
        self._pushed(self.app._browser_snapshot)

    def _fit_switcher_tabs(self, *_args):
        stack = [self]
        while stack:
            widget = stack.pop()
            if isinstance(widget, Adw.ViewSwitcher) and widget.get_ancestor(Adw.HeaderBar) is not None:
                layout = widget.get_layout_manager()
                if isinstance(layout, Gtk.BoxLayout):
                    layout.set_homogeneous(False)
                    layout.set_spacing(4)
            child = widget.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()

    def _inline_tabs(self, *_args):
        """D-1162 (L-90): the narrow window keeps the tabs at the top, pinned under "Preferences" while
        the page scrolls, instead of a bar at the bottom: icons above short labels, the last reading
        "Browser" so it isn't cut."""
        if self.inline_tabs is not None:
            return
        found = {}
        stack = [self]
        while stack:
            widget = stack.pop()
            for kind in (Adw.ViewStack, Adw.ViewSwitcherBar, Adw.ToolbarView):
                if isinstance(widget, kind):
                    found.setdefault(kind, widget)
            child = widget.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        view_stack, bar = found.get(Adw.ViewStack), found.get(Adw.ViewSwitcherBar)
        toolbar = bar.get_ancestor(Adw.ToolbarView) if bar is not None else None
        if view_stack is None or toolbar is None:
            return
        # The bottom bar's own switcher (icons above labels), moved to the top as one segmented row.
        self.inline_tabs = Adw.ViewSwitcher(
            stack=view_stack,
            policy=Adw.ViewSwitcherPolicy.NARROW,
            visible=False,
            css_classes=["preferences-inline-tabs"],
        )
        toolbar.add_top_bar(self.inline_tabs)
        self._tabs_bar = bar
        bar.connect("notify::reveal", self._narrow_tabs)
        self._narrow_tabs()

    def _narrow_tabs(self, *_args):
        narrow = self._tabs_bar.get_reveal()
        self.inline_tabs.set_visible(narrow)
        self._tabs_bar.set_visible(not narrow)
        key = "settings.tab.browserCompanion" + (".short" if narrow else "")
        self.pages["browserCompanion"].set_title(text(key))

    def _recording(self):
        # L-58 (D103 §1): grouped by question.
        group = Adw.PreferencesGroup(title=text("settings.recording.group.starting"))
        self.pages["recording"].add(group)
        self.shortcut = Adw.ActionRow(title=text("settings.recording.shortcut.title"), use_markup=False)
        self.change_shortcut = Gtk.Button(label=text("settings.recording.changeShortcut"), valign=Gtk.Align.CENTER)
        self.change_shortcut.connect("clicked", lambda *_: self.app.configure_global_shortcut())
        self.shortcut.add_suffix(self.change_shortcut)
        group.add(self.shortcut)
        self.explain = Adw.SwitchRow(
            title=text("settings.recording.firstRecord.title"),
            subtitle=text("settings.recording.firstRecord.subtitle"),
            use_markup=False,
        )
        self.settings.bind("skip-record-first", self.explain, "active", Gio.SettingsBindFlags.INVERT_BOOLEAN)
        group.add(first_line_switch(self.explain))
        # D107 §1: connected, a green dot and the browser right of the heading. D-1162 (L-90): any other
        # state is the group's note, one line under its title: "Needs the browser companion. Set it up"
        # (the link opens Browser companion), with the switch greyed.
        status = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        self.browser_meetings_dot = status_dot(connected=True)
        status.append(self.browser_meetings_dot)
        self.browser_meetings_status = Gtk.Label(xalign=1, wrap=True, css_classes=["dim-label"])
        status.append(self.browser_meetings_status)
        # Kept for its label and its click: the note's link activates it.
        self.browser_set_up = Gtk.Button(label=text("settings.recording.browser.setUp"))
        self.browser_set_up.connect("clicked", lambda *_: self.set_visible_page_name("browserCompanion"))
        self.browser_meetings = Adw.PreferencesGroup(
            title=text("settings.recording.group.browser"), header_suffix=status
        )
        self.browser_meetings_note = None
        self.pages["recording"].add(self.browser_meetings)
        self.automatic = Adw.SwitchRow(
            title=text("settings.recording.autoRecord.title"),
            subtitle=text("settings.recording.autoRecord.subtitleShort"),
            use_markup=False,
        )
        self.automatic.connect("notify::active", self._automatic_changed)
        self.browser_meetings.add(first_line_switch(self.automatic))
        self.browser_meetings.set_visible(self.app.browser_companion_available)
        # D60: Test recording at the foot, disabled while any recording or test runs. D-1162 (L-90):
        # every row with a button sits in a card, so Test ends on the same right edge as the others.
        self.test_button = Gtk.Button(label=text("settings.recording.test.button"), valign=Gtk.Align.CENTER)
        # Its accessible name is its text, "Test", read inside the "Test recording" row.
        self.test_button.connect("clicked", lambda *_: self.app.open_test_recording(self))
        self.test_row = Adw.ActionRow(
            title=text("test.action"), subtitle=text("settings.recording.test.descriptionShort"), use_markup=False
        )
        self.test_row.add_suffix(self.test_button)
        test_group = Adw.PreferencesGroup()
        test_group.add(self.test_row)
        self.pages["recording"].add(test_group)
        self._test_handler = self.app.sound_check.connect("changed", self.refresh_test) if self.app.sound_check else 0

    def _transcription(self):
        page = self.pages["transcription"]
        # D107 §1: no line above Transcription; its privacy footnote sits at the foot of the page.
        speech = Adw.PreferencesGroup(
            title=text("settings.transcription.speech.heading"),
            description=text("models.keepTranscript"),
        )
        speech.update_property([Gtk.AccessibleProperty.LABEL], [text("settings.transcription.speech.a11y")])
        self.whistle = Adw.PreferencesRow(css_classes=["speech-model-selected"])
        row = Gtk.Box(spacing=12, margin_top=12, margin_bottom=12, margin_start=16, margin_end=16)
        self._speech_group = Gtk.CheckButton()
        radio = self.whistle_radio = Gtk.CheckButton(group=self._speech_group, active=True)
        radio.connect("toggled", self._speech_selected, "whistle")
        radio.update_property([Gtk.AccessibleProperty.LABEL], [text("models.whistle.name")])
        row.append(first_line(radio))
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
        name = Gtk.Box(spacing=8)
        name.append(Gtk.Label(label=text("models.whistle.name"), xalign=0, css_classes=["heading"]))
        details.append(name)
        details.append(
            Gtk.Label(
                label=text("models.whistle.description.short"),
                wrap=True,
                xalign=0,
                css_classes=["dim-label", "caption"],
            )
        )
        self.whistle_status = Gtk.Label(
            label=text("models.status.inUse"), xalign=0, css_classes=["success", "caption", "heading"]
        )
        details.append(self.whistle_status)
        row.append(details)
        row.append(first_line(Gtk.Label(label=text("models.builtIn"), css_classes=["dim-label", "caption"])))
        self.whistle.set_child(row)
        speech.add(self.whistle)
        if self.app.speech_models is not None:
            from .parakeet_model import MODEL_ID

            snap = self.app.speech_models.snapshot()
            parakeet_ok = bool(snap.get("available", True))
            cohere_ok = bool(snap.get("cohere", {}).get("available"))
            if parakeet_ok:
                # D107 §1: the same layout as Whistle; radio and Download top-aligned with the name.
                self.parakeet = Adw.PreferencesRow()
                self.parakeet.update_property([Gtk.AccessibleProperty.LABEL], [text("models.parakeetUltra.name")])
                row = Gtk.Box(spacing=12, margin_top=12, margin_bottom=12, margin_start=16, margin_end=16)
                self.parakeet_radio = Gtk.CheckButton(group=self._speech_group)
                self.parakeet_radio.update_property([Gtk.AccessibleProperty.LABEL], [text("models.parakeetUltra.name")])
                self.parakeet_radio.connect("toggled", self._speech_selected, MODEL_ID)
                row.append(first_line(self.parakeet_radio))
                details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
                details.append(Gtk.Label(label=text("models.parakeetUltra.name"), xalign=0, css_classes=["heading"]))
                details.append(
                    Gtk.Label(
                        label=text("models.parakeetUltra.description.short"),
                        wrap=True,
                        xalign=0,
                        css_classes=["dim-label", "caption"],
                    )
                )
                self.parakeet_status = Gtk.Label(xalign=0)
                details.append(self.parakeet_status)
                self.parakeet_progress = Gtk.ProgressBar()
                self.parakeet_progress.update_property(
                    [Gtk.AccessibleProperty.LABEL],
                    [text("models.downloading.a11y", model=text("models.parakeetUltra.name"))],
                )
                details.append(self.parakeet_progress)
                row.append(details)
                self.parakeet_action = first_line(Gtk.Button())
                self.parakeet_action.connect("clicked", self._model_action)
                row.append(self.parakeet_action)
                self.parakeet.set_child(row)
                speech.add(self.parakeet)
            if cohere_ok:
                from . import cohere_model

                self.cohere = Adw.PreferencesRow()
                self.cohere.update_property([Gtk.AccessibleProperty.LABEL], [text("models.cohereNano.name")])
                crow = Gtk.Box(spacing=12, margin_top=12, margin_bottom=12, margin_start=16, margin_end=16)
                self.cohere_radio = Gtk.CheckButton(group=self._speech_group)
                self.cohere_radio.update_property([Gtk.AccessibleProperty.LABEL], [text("models.cohereNano.name")])
                self.cohere_radio.connect("toggled", self._speech_selected, cohere_model.MODEL_ID)
                crow.append(first_line(self.cohere_radio))
                cdetails = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
                cdetails.append(Gtk.Label(label=text("models.cohereNano.name"), xalign=0, css_classes=["heading"]))
                cdetails.append(
                    Gtk.Label(
                        label=text("models.cohereNano.description.short"),
                        wrap=True,
                        xalign=0,
                        css_classes=["dim-label", "caption"],
                    )
                )
                cdetails.append(
                    Gtk.Label(
                        label=text("models.cohereNano.tradeoffNote"),
                        wrap=True,
                        xalign=0,
                        css_classes=["dim-label", "caption"],
                    )
                )
                self.cohere_status = Gtk.Label(xalign=0)
                cdetails.append(self.cohere_status)
                self.cohere_progress = Gtk.ProgressBar()
                self.cohere_progress.update_property(
                    [Gtk.AccessibleProperty.LABEL],
                    [text("models.downloading.a11y", model=text("models.cohereNano.name"))],
                )
                cdetails.append(self.cohere_progress)
                crow.append(cdetails)
                self.cohere_action = first_line(Gtk.Button())
                self.cohere_action.connect("clicked", self._cohere_action)
                crow.append(self.cohere_action)
                self.cohere.set_child(crow)
                speech.add(self.cohere)
            if parakeet_ok or cohere_ok:
                self.model_line = Gtk.Label(wrap=True, xalign=0, css_classes=["dim-label"])
                speech.add(self.model_line)
            if parakeet_ok:
                from .parakeet_suggestion_widget import ParakeetSuggestion

                # D-1060: the Parakeet Ultra row above already has Download; the card
                # recommends it and can be dismissed, without a second Download button.
                self.parakeet_suggestion = ParakeetSuggestion(self.app, download=False)
                speech.add(self.parakeet_suggestion)
                self.app.speech_models.refresh_suggestion()
            if cohere_ok:
                self.style_row = Adw.ComboRow(
                    title=text("settings.transcriptStyle"),
                    model=Gtk.StringList.new(
                        [text("settings.transcriptStyle.clean"), text("settings.transcriptStyle.verbatim")]
                    ),
                    selected=int(self.settings.get_string("transcript-style") == "verbatim"),
                )
                self.style_row.connect("notify::selected", self._style_changed)
                speech.add(self.style_row)
                self.style_help = caption("settings.transcriptStyle.help")
                speech.add(self.style_help)
            self.render_models()
        page.add(speech)
        self._speakers_models(page)
        if service := getattr(self.app, "summaries", None):
            from .summary_widgets import model_group, title_group

            page.add(title_group(service, self._ask_remove) if service.titles_only else model_group(service))
        if getattr(self.app, "embedding_models", None) is not None:
            self._embedding_row(page)
        self.transcription_footnote = footnote(text("settings.transcription.footnote"))
        page.add(self.transcription_footnote)
        # Source/unsupported-architecture builds never claim an absent bundle.
        self.whistle.set_visible(self.app.writing_available)

    def _style_changed(self, row, _property):
        self.settings.set_string("transcript-style", ("clean", "verbatim")[row.get_selected()])

    def _embedding_row(self, page):
        name = text("models.semanticSearch.name")
        group = Adw.PreferencesGroup()
        self.embedding_row = Adw.ActionRow(title=name, use_markup=False)
        self.embedding_action = Gtk.Button(valign=Gtk.Align.CENTER)
        self.embedding_action.connect("clicked", self._embedding_action)
        self.embedding_row.add_suffix(self.embedding_action)
        self.embedding_progress = Gtk.ProgressBar()
        self.embedding_progress.update_property(
            [Gtk.AccessibleProperty.LABEL], [text("models.downloading.a11y", model=name)]
        )
        group.add(self.embedding_row)
        group.add(self.embedding_progress)
        page.add(group)
        self.render_embedding()

    def render_embedding(self):
        if not hasattr(self, "embedding_row"):
            return
        from .embedding_model import DOWNLOAD_BYTES
        from .ux_formats import size

        state = self.app.embedding_models.snapshot()
        if state["downloading"]:
            status = text("models.status.downloading", percent=state["percent"])
            action = "common.cancel"
        elif state["downloaded"]:
            status = text("models.status.downloaded")
            action = "models.remove"
        else:
            status = text("format.size.download", size=size(DOWNLOAD_BYTES))
            action = "common.tryAgain" if state["error"] else "models.download"
        if state["error"]:
            status = text(state.get("detail") or "models.semanticSearch.downloadFailed")
        self.embedding_row.set_subtitle(text("models.semanticSearch.description.short") + "\n" + status)
        self.embedding_action.set_label(text(action))
        remove_style(self.embedding_action, action == "models.remove")
        self.embedding_action.set_sensitive(not state["busy"] or state["downloading"])
        self.embedding_progress.set_visible(state["downloading"])
        self.embedding_progress.set_fraction(state["percent"] / 100)

    def _embedding_action(self, *_):
        from .embedding_model import INSTALLED_BYTES

        models = self.app.embedding_models
        state = models.snapshot()
        if state["downloading"]:
            models.cancel_download()
        elif removable(models):

            def confirmed():
                if removable(models):
                    models.remove()

            self._ask_remove(text("models.semanticSearch.name"), INSTALLED_BYTES, confirmed)
        elif not state["busy"]:
            models.download()

    def _speakers_models(self, page):
        if self.app.diarization_models is None:
            group = Adw.PreferencesGroup(title=text("common.speakers"))
            self._saved_voices_row(group)
            page.add(group)
            self.render_voices()
            return  # Whistle-only builds can still forget private saved voices.
        from .nemotron_model import DOWNLOAD_BYTES
        from .ux_formats import size

        group = Adw.PreferencesGroup(
            title=text("common.speakers"), description=text("settings.transcription.speakers.description")
        )
        self.nemotron = Adw.PreferencesRow()
        self.nemotron.update_property([Gtk.AccessibleProperty.LABEL], [text("models.tellSpeakersApart.name")])
        row = Gtk.Box(spacing=12, margin_top=12, margin_bottom=12, margin_start=16, margin_end=16)
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
        title = Gtk.Box(spacing=8)
        title.append(Gtk.Label(label=text("models.tellSpeakersApart.name"), xalign=0, css_classes=["heading"]))
        self.nemotron_size = Gtk.Label(
            label=text(
                "models.sizeWithEngine",
                model=text("models.nemotron.name"),
                size=text("format.size.download", size=size(DOWNLOAD_BYTES)),
            ),
            xalign=0,
            css_classes=["dim-label", "caption"],
        )
        title.append(self.nemotron_size)
        details.append(title)
        details.append(
            Gtk.Label(
                label=text("models.tellSpeakersApart.description.short"),
                xalign=0,
                wrap=True,
                css_classes=["dim-label", "caption"],
            )
        )
        self.nemotron_status = Gtk.Label(xalign=0)
        details.append(self.nemotron_status)
        self.nemotron_progress = Gtk.ProgressBar()
        self.nemotron_progress.update_property(
            [Gtk.AccessibleProperty.LABEL], [text("models.downloading.a11y", model=text("models.nemotron.name"))]
        )
        details.append(self.nemotron_progress)
        row.append(details)
        self.nemotron_remove = remove_style(
            Gtk.Button(label=text("models.remove"), valign=Gtk.Align.CENTER, visible=False), True
        )
        self.nemotron_remove.connect("clicked", lambda *_: self._ask_remove_diarization())
        row.append(self.nemotron_remove)
        self.nemotron_action = Gtk.Button(valign=Gtk.Align.CENTER)
        self.nemotron_action.connect("clicked", self._nemotron_action)
        row.append(self.nemotron_action)
        self.nemotron.set_child(row)
        group.add(self.nemotron)
        self.nemotron_line = Gtk.Label(wrap=True, xalign=0, css_classes=["dim-label"])
        group.add(self.nemotron_line)
        self.recognise = Adw.PreferencesRow()
        row = Gtk.Box(spacing=12, margin_top=12, margin_bottom=12, margin_start=16, margin_end=16)
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
        title = Gtk.Box(spacing=8)
        title.append(Gtk.Label(label=text("models.recogniseVoices.name"), xalign=0, css_classes=["heading"]))
        from .campplus_model import DOWNLOAD_BYTES as VOICE_BYTES

        self.voice_size = Gtk.Label(
            label=text("format.size.download", size=size(VOICE_BYTES)),
            xalign=0,
            css_classes=["dim-label", "caption"],
        )
        title.append(self.voice_size)
        details.append(title)
        details.append(
            Gtk.Label(
                label=text("settings.phone.speakers.recognise.subtitle"),
                xalign=0,
                wrap=True,
                css_classes=["dim-label", "caption"],
            )
        )
        self.voice_status = Gtk.Label(xalign=0)
        self.voice_progress = Gtk.ProgressBar(visible=False)
        self.voice_progress.update_property(
            [Gtk.AccessibleProperty.LABEL], [text("models.downloading.a11y", model=text("models.recogniseVoices.name"))]
        )
        details.append(self.voice_status)
        details.append(self.voice_progress)
        row.append(details)
        self.voice_remove = remove_style(
            Gtk.Button(label=text("models.remove"), valign=Gtk.Align.CENTER, visible=False), True
        )
        self.voice_remove.connect("clicked", lambda *_: self._ask_remove_voices())
        row.append(self.voice_remove)
        self.voice_action = Gtk.Button(label=text("models.download"), valign=Gtk.Align.CENTER)
        self.voice_action.connect("clicked", self._voice_action)
        row.append(self.voice_action)
        self.recognise.set_child(row)
        group.add(self.recognise)
        self.voice_line = Gtk.Label(wrap=True, xalign=0, css_classes=["dim-label"], visible=False)
        group.add(self.voice_line)
        # L-60 (D106 §3): the default of Remember this voice, between Recognise saved voices and Saved voices.
        self.remember_default = Adw.SwitchRow(
            title=text("voices.rememberDefault.title"),
            subtitle=text("voices.rememberDefault.subtitle"),
            use_markup=False,
        )
        self.settings.bind("remember-voices", self.remember_default, "active", Gio.SettingsBindFlags.DEFAULT)
        self.remember_default.connect("notify::active", self._remember_default_changed)
        group.add(first_line_switch(self.remember_default))
        self._saved_voices_row(group)
        page.add(group)
        self.render_diarization()

    def _remember_default_changed(self, *_):
        # Choosing here answers the voices question too: it is never asked after,
        # and an open one closes so its later response cannot overwrite this.
        if self.closed:
            return  # The binding outlives a closed Preferences; only an open one answers.
        if self.settings.get_string("voice-setup") == "unanswered":
            self.settings.set_string("voice-setup", "enabled" if self.remember_default.get_active() else "declined")
        close = getattr(self.app, "close_voice_question", None)
        if close is not None:
            close()

    def _saved_voices_row(self, group):
        self.saved_voices_row = Adw.ActionRow(title=text("common.savedVoices"), activatable=True, use_markup=False)
        self.saved_voices_row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        self.saved_voices_row.connect("activated", self._show_voices)
        group.add(self.saved_voices_row)

    def _show_voices(self, *_):
        from .saved_voices_page import SavedVoicesPage

        if self.saved_voices_page is None:
            self.saved_voices_page = SavedVoicesPage(self)
        self.push_subpage(self.saved_voices_page)
        self.saved_voices_page.refresh()

    def _ask_remove(self, name, installed_bytes, remove):
        """D117: Remove… never deletes. It opens HARMONY §7 confirmation 6, whose
        destructive primary is the only control that removes the model's files.
        Return and Esc are Cancel; Cancel leaves every file in place."""
        from .trash_dialog import confirm
        from .ux_formats import size

        self.removal = confirm(
            self,
            text("confirm.removeModel.title", model=name),
            text("confirm.removeModel.body", size=size(installed_bytes)),
            text("confirm.removeModel.primary"),
            remove,
        )
        self.removal.connect("closed", self._removal_closed)
        return self.removal

    def _removal_closed(self, dialog):
        if self.removal is dialog:
            self.removal = None

    def _ask_remove_diarization(self):
        from .nemotron_model import INSTALLED_BYTES

        def remove():
            if removable(self.app.diarization_models):
                self._remove_optional(self.app.diarization_models)
            self.render_diarization()

        return self._ask_remove(text("models.nemotron.name"), INSTALLED_BYTES, remove)

    def _ask_remove_voices(self):
        from .campplus_model import INSTALLED_BYTES

        def remove():
            if removable(self.app.voice_models):
                self._remove_optional(self.app.voice_models)
            self.render_voices()

        return self._ask_remove(text("models.recogniseVoices.name"), INSTALLED_BYTES, remove)

    def _ask_remove_speech(self):
        from .parakeet_model import INSTALLED_BYTES

        def remove():
            # Removing the model in use falls back to Whistle (models.parakeetUltra.removedFallback).
            if removable(self.app.speech_models):
                self.app.speech_models.remove()
            self.render_models()

        return self._ask_remove(text("models.parakeetUltra.name"), INSTALLED_BYTES, remove)

    def _ask_remove_cohere(self):
        from . import cohere_model

        def remove():
            models = self.app.speech_models
            cstate = models.snapshot().get("cohere", {}) if models is not None else {}
            if (
                cstate.get("downloaded")
                and not cstate.get("downloading")
                and not cstate.get("busy")
                and not cstate.get("local_override")
            ):
                models.remove(cohere_model.MODEL_ID)
            self.render_models()

        return self._ask_remove(text("models.cohereNano.name"), cohere_model.INSTALLED_BYTES, remove)

    def _remove_optional(self, models):
        self.app.voice_setup.end()  # Remove ends `Remember voices` (D-977).
        models.remove()

    def _voice_action(self, *_):
        models = self.app.voice_models
        if models is None:
            return
        state = models.snapshot()
        if state["downloading"]:
            self.app.voice_setup.end()  # Cancel ends `Remember voices` (D-977).
            models.cancel_download()
        elif state["downloaded"] and state["error"]:
            models.retry()
        elif state["downloaded"]:
            self._ask_remove_voices()  # D117: the second step removes.
        else:
            models.download()
        self.render_voices()

    def render_voices(self):
        snapshot = self.app.voice_store.snapshot()
        count = len(snapshot["voices"])
        if hasattr(self, "saved_voices_row"):
            # D107 §1: the Saved voices wording, "Voiceprints are made on this computer."
            self.saved_voices_row.set_subtitle(
                plural("settings.transcription.savedVoices.summary.madeOn", count)
                if count
                else text("settings.transcription.savedVoices.summary.madeOn.none")
            )
        if self.saved_voices_page is not None:
            self.saved_voices_page.refresh()
        if not hasattr(self, "voice_action"):
            return
        from .campplus_model import DOWNLOAD_BYTES as VOICE_BYTES

        models = self.app.voice_models
        state = (
            models.snapshot()
            if models
            else dict(downloaded=False, busy=False, downloading=False, percent=0, error=False, ready=False)
        )
        enabled = bool(self.app.diarization_models and self.app.diarization_models.snapshot().get("ready"))
        if state["downloading"]:
            status, action = text("models.status.downloading", percent=state["percent"]), text("common.cancel")
        elif not enabled:
            status, action = (
                text("models.status.needsTellApart"),
                text("models.remove" if state["downloaded"] else "models.download"),
            )
        elif state.get("ready"):
            status, action = on_with_size(VOICE_BYTES), text("models.remove")
        elif state["downloaded"]:
            status, action = (
                text("models.status.downloaded"),
                text("common.tryAgain" if state["error"] else "models.remove"),
            )
        else:
            status, action = (
                text("models.status.notDownloaded"),
                text("common.tryAgain" if state["error"] else "models.download"),
            )
        self.voice_status.set_label(status)
        self.voice_size.set_visible(not (enabled and state.get("ready")))
        self.voice_status.set_css_classes(
            ["success", "caption", "heading"] if enabled and state.get("ready") else ["dim-label", "caption"]
        )
        self.voice_action.set_label(action)
        remove_style(self.voice_action, action == text("models.remove"))
        self.voice_action.set_sensitive(
            models is not None and (enabled or state["downloaded"]) and (not state["busy"] or state["downloading"])
        )
        self.voice_progress.set_visible(state["downloading"])
        self.voice_progress.set_fraction(state["percent"] / 100)
        self.voice_remove.set_visible(state["downloaded"] and state["error"])
        self.voice_remove.set_sensitive(not state["busy"])
        self.voice_line.set_css_classes(["error", "error-line"] if state["error"] else ["dim-label"])
        self.voice_line.set_visible(state["error"] and not state.get("runtime_error"))
        self.voice_line.set_label(
            text("errors.modelDownloadFailed.line", model=text("models.recogniseVoices.name")) if state["error"] else ""
        )

    def _nemotron_action(self, *_):
        models = self.app.diarization_models
        if models is None:
            return
        state = models.snapshot()
        if state["downloading"]:
            self.app.voice_setup.end()  # Cancel ends `Remember voices` (D-977).
            models.cancel_download()
        elif state["downloaded"] and state["error"]:
            models.retry()
        elif state["downloaded"]:
            self._ask_remove_diarization()  # D117: the second step removes.
        else:
            models.download()
        self.render_diarization()

    def render_diarization(self):
        self.render_voices()
        if not hasattr(self, "nemotron"):
            return
        from .nemotron_model import DOWNLOAD_BYTES as NEMOTRON_BYTES

        models = self.app.diarization_models
        state = (
            models.snapshot()
            if models
            else dict(downloaded=False, busy=False, downloading=False, percent=0, error=False, ready=False)
        )
        if state["downloading"]:
            status, action = text("models.status.downloading", percent=state["percent"]), text("common.cancel")
        elif state.get("ready"):
            status, action = on_with_size(NEMOTRON_BYTES), text("models.remove")
        elif state["downloaded"]:
            status = text("models.status.downloaded")
            action = text("common.tryAgain" if state["error"] else "models.remove")
        else:
            status = text("models.status.notDownloaded")
            action = text("common.tryAgain" if state["error"] else "models.download")
        self.nemotron_status.set_label(status)
        self.nemotron_size.set_visible(not state.get("ready"))
        self.nemotron_status.set_css_classes(
            ["success", "caption", "heading"] if state.get("ready") else ["dim-label", "caption"]
        )
        self.nemotron_action.set_label(action)
        remove_style(self.nemotron_action, action == text("models.remove"))
        self.nemotron_action.set_sensitive(models is not None and (not state["busy"] or state["downloading"]))
        self.nemotron_progress.set_visible(state["downloading"])
        self.nemotron_progress.set_fraction(state["percent"] / 100)
        self.nemotron_remove.set_visible(state["downloaded"] and state["error"])
        self.nemotron_remove.set_sensitive(not state["busy"])
        self.nemotron_line.set_css_classes(["error", "error-line"] if state["error"] else ["dim-label"])
        self.nemotron_line.set_visible(state["error"] and not state.get("runtime_error"))
        self.nemotron_line.set_label(
            text("errors.modelDownloadFailed.line", model=text("models.nemotron.name")) if state["error"] else ""
        )

    def _speech_selected(self, radio, model):
        if radio.get_active() and not self._updating and self.app.speech_models:
            self.app.speech_models.select(model)
            self.render_models()

    def _model_action(self, *_):
        models = self.app.speech_models
        state = models.snapshot()
        if not state.get("available", True):
            return
        if state["downloading"]:
            models.cancel_download()
        elif state["downloaded"]:
            self._ask_remove_speech()  # D117: the second step removes.
        else:
            models.download()
        self.render_models()

    def _cohere_action(self, *_):
        from . import cohere_model

        models = self.app.speech_models
        cstate = models.snapshot().get("cohere", {})
        if cstate.get("downloading"):
            models.cancel_download(cohere_model.MODEL_ID)
        elif cstate.get("downloaded"):
            self._ask_remove_cohere()  # D117: the second step removes.
        else:
            models.download(cohere_model.MODEL_ID)
        self.render_models()

    def render_models(self):
        self.render_diarization()
        models = self.app.speech_models
        if models is None or (not hasattr(self, "parakeet") and not hasattr(self, "cohere")):
            return
        from . import cohere_model
        from .parakeet_model import DOWNLOAD_BYTES, MODEL_ID
        from .ux_formats import size

        state = models.snapshot()
        from .parakeet_suggestion import offer

        if hasattr(self, "parakeet_suggestion"):
            self.parakeet_suggestion.set_visible(
                offer(state, self.settings.get_boolean("parakeet-suggestion-dismissed"))
            )
        selected = state["selected"]
        whistle_chosen = selected == "whistle"
        chosen = selected == MODEL_ID
        cohere_chosen = cohere_model.offers_style(selected)
        self._updating = True
        self.whistle_radio.set_active(whistle_chosen)
        if hasattr(self, "parakeet_radio"):
            self.parakeet_radio.set_active(chosen)
        if hasattr(self, "cohere_radio"):
            self.cohere_radio.set_active(cohere_chosen)
            self.style_row.set_visible(cohere_chosen)
            self.style_help.set_visible(cohere_chosen)
        self._updating = False
        self.whistle_status.set_visible(whistle_chosen)
        self.whistle.set_css_classes(["speech-model-selected"] if whistle_chosen else [])
        if hasattr(self, "parakeet"):
            if chosen:
                self.parakeet.add_css_class("speech-model-selected")
            else:
                self.parakeet.remove_css_class("speech-model-selected")
            self.parakeet_radio.set_sensitive(state["downloaded"] and not state["busy"])
            self.parakeet_action.set_sensitive(not state["busy"] or state["downloading"])
            self.parakeet_progress.set_visible(state["downloading"])
            self.parakeet_progress.set_fraction(state["percent"] / 100)
            if state["downloading"]:
                status = text("models.status.downloading", percent=state["percent"])
                action = text("common.cancel")
            elif state["downloaded"]:
                status = text("models.status.inUse" if chosen else "models.status.downloaded")
                action = text("models.remove")
            else:
                status = text("format.size.download", size=size(DOWNLOAD_BYTES))
                action = text("common.tryAgain" if state["error"] else "models.download")
            self.parakeet_status.set_css_classes(
                ["success", "caption", "heading"] if chosen else ["dim-label", "caption"]
            )
            self.parakeet_status.set_label(status)
            self.parakeet_action.set_label(action)
            remove_style(self.parakeet_action, action == text("models.remove"))
        cstate = state.get("cohere", {})
        if hasattr(self, "cohere"):
            if cohere_chosen:
                self.cohere.add_css_class("speech-model-selected")
            else:
                self.cohere.remove_css_class("speech-model-selected")
            self.cohere_radio.set_sensitive(bool(cstate.get("downloaded")) and not cstate.get("busy"))
            self.cohere_action.set_sensitive(
                (not cstate.get("busy") or bool(cstate.get("downloading"))) and not cstate.get("local_override")
            )
            self.cohere_progress.set_visible(bool(cstate.get("downloading")))
            self.cohere_progress.set_fraction(cstate.get("percent", 0) / 100)
            if cstate.get("downloading"):
                cstatus = text("models.status.downloading", percent=cstate.get("percent", 0))
                caction = text("common.cancel")
            elif cstate.get("downloaded"):
                cstatus = text("models.status.inUse" if cohere_chosen else "models.status.downloaded")
                caction = text("models.remove")
            else:
                cstatus = text("format.size.download", size=size(cohere_model.DOWNLOAD_BYTES))
                caction = text("common.tryAgain" if cstate.get("error") else "models.download")
            self.cohere_status.set_css_classes(
                ["success", "caption", "heading"] if cohere_chosen else ["dim-label", "caption"]
            )
            self.cohere_status.set_label(cstatus)
            self.cohere_action.set_label(caction)
            remove_style(self.cohere_action, caction == text("models.remove"))
            self.cohere_action.set_visible(not cstate.get("local_override"))
        line = text(state["notice"]) if state["notice"] and state["notice"] != "models.parakeetUltra.nowDefault" else ""
        if not line and cstate.get("notice"):
            line = text(cstate["notice"])
        is_error = bool(state["error"] or cstate.get("error"))
        if state["error"]:
            line = text("errors.modelDownloadFailed.line", model=text("models.parakeetUltra.name"))
        elif cstate.get("error"):
            line = text("errors.modelDownloadFailed.line", model=text("models.cohereNano.name"))
        self.model_line.set_css_classes(["error", "error-line"] if is_error else ["dim-label"])
        self.model_line.set_label(line)
        self.model_line.set_visible(bool(line))

    def _library(self):
        # D107 §1: two sections. "Library folder": the folder card, the Trash caption under it.
        page = self.pages["library"]
        group = Adw.PreferencesGroup(
            title=text("settings.library.folder.title"), description=text("settings.library.folder.descriptionShort")
        )
        page.add(group)
        self.folder = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        self.show_folder = Gtk.Button(label=text("settings.library.show"), valign=Gtk.Align.CENTER)
        self.show_folder.connect("clicked", lambda *_: self._show_folder())
        self.move = Gtk.Button(label=text("settings.library.move"), valign=Gtk.Align.CENTER)
        self.move.connect("clicked", lambda *_: self._choose_folder())
        self.move.set_sensitive(True)
        self.move.set_visible(not self.app.in_flatpak)
        self.folder.add_suffix(self.show_folder)
        self.folder.add_suffix(self.move)
        group.add(self.folder)
        self.folder_group = group
        self.other_folders = {}
        # D101 §3: GNOME keeps its in-app Trash; the caption says how to restore (Help keeps help.trash.body).
        self.deleted_caption = caption("settings.library.deleted.caption")
        group.add(self.deleted_caption)
        self.move_lines = Adw.PreferencesGroup(visible=False)  # shown only while a move has lines
        page.add(self.move_lines)
        self._move_rows = []
        # "38 meetings · 2.4 GB": sizing walks the folders, so it runs on its own worker (bug class #2).
        self.library_stats = None
        self._stats_key = None
        self._stats_future = None
        self._stats_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-lib-stats")
        # "Keeping a copy": Export all as ZIP, with the backup caption under the card.
        copy = Adw.PreferencesGroup(title=text("settings.library.group.keepingCopy"))
        page.add(copy)
        self.zip_row = Adw.ActionRow(
            title=text("settings.library.zip.title"), subtitle=text("settings.library.zip.subtitle"), use_markup=False
        )
        self.zip_row.set_subtitle_lines(0)
        self.zip_button = Gtk.Button(label=text("common.exportEllipsis"), valign=Gtk.Align.CENTER, sensitive=False)
        self.zip_button.connect("clicked", self._export_zip)
        self.zip_row.add_suffix(self.zip_button)
        copy.add(self.zip_row)
        self.backup_caption = caption("settings.library.backUp.caption")
        copy.add(self.backup_caption)

    def _library_window(self):
        windows = [self.app.get_active_window(), *self.app.get_windows()]
        return next((window for window in windows if window is not None and hasattr(window, "snapshot")), None)

    def _export_zip(self, *_):
        window = self._library_window()
        if window is not None:
            window.activate_action("win.export-zip", None)

    def refresh_library(self):
        window = self._library_window()
        action = window.lookup_action("export-zip") if window is not None else None
        self.zip_button.set_sensitive(bool(action and action.get_enabled()))
        snapshot = getattr(window, "snapshot", None)
        if snapshot is None or snapshot.unavailable:
            # An unplugged or missing Library must not keep showing its old "N meetings · size".
            self._stats_key = None
            if self.library_stats is not None:
                self.library_stats = None
                self.render_folder()
            return
        # Re-size only when the listing changes (bug class #3): a new, deleted or moved meeting, a
        # moved Library, or a v2 meeting whose root .opus was published, rewritten or removed while
        # its working folder and lifecycle stayed the same.
        try:
            root = library_root()
        except OSError:
            self.render_folder()
            return
        key = (root, tuple(sorted(map(self._stats_fingerprint, snapshot.meetings), key=repr)))
        if key == self._stats_key or self._stats_future is not None:
            return
        self._stats_key = key
        count = len(snapshot.meetings)
        self._stats_future = self._stats_executor.submit(library_usage, root, self.cancelled)
        self._stats_future.add_done_callback(lambda future: GLib.idle_add(self._stats_ready, future, count, key))

    @staticmethod
    def _stats_fingerprint(meeting):
        return (
            meeting.directory,
            meeting.lifecycle,
            meeting.published_file,
            meeting.published_missing,
            meeting.audio_size_bytes,
            meeting.transcript,
        )

    def _stats_ready(self, future, count, key):
        self._stats_future = None
        if self.closed:
            return False
        if key != self._stats_key:
            # The Library went away while it was being sized: drop the result.
            return False
        try:
            used = future.result()
        except Exception:
            LOG.exception("Could not size the Library")
            return False
        from .ux_formats import size

        self.library_stats = text(
            "settings.library.stats", meetings=plural("library.meetingCount", count), size=size(used)
        )
        self.render_folder()
        # A listing change that arrived while this size was computed is picked up now.
        self.refresh_library()
        return False

    def _browser(self):
        # D107 §1: heading and description above the companion card; "Works with…" in the card.
        page = self.pages["browserCompanion"]
        group = Adw.PreferencesGroup(title=text("settings.browser.heading"), description=text("settings.browser.body"))
        page.add(group)
        self.browser = Adw.ActionRow(
            title=text("settings.browser.status.notSetUp"),
            subtitle=text("companion.worksWith"),
            use_markup=False,
            subtitle_lines=0,
        )
        self.browser_dot = status_dot(connected=False)
        self.browser.add_prefix(self.browser_dot)
        setup = self.browser_setup = Gtk.Button(
            label=text("common.tryAgain"),
            valign=Gtk.Align.CENTER,
            visible=False,
        )
        setup.connect("clicked", self.app.retry_browser_connection)
        self.browser.add_suffix(setup)
        self.browser_add = Gtk.Button(label=text("browser.state.addGeneric"), valign=Gtk.Align.CENTER, visible=False)
        self.browser_add.connect("clicked", self._add_companion)
        self.browser.add_suffix(self.browser_add)
        self.browser_add_local = Gtk.Button(
            label=text("companion.local.add"),
            valign=Gtk.Align.CENTER,
            css_classes=["flat"],
            visible=False,
        )
        self.browser_add_local.connect("clicked", lambda *_: self.app.on_companion_add(parent=self, local=True))
        self.browser.add_suffix(self.browser_add_local)
        # New in D107: Remove… opens the browser's Extensions page; Zirmeto can't remove the extension itself.
        self.browser_remove = Gtk.Button(label=text("settings.browser.remove"), valign=Gtk.Align.CENTER, visible=False)
        self.browser_remove.connect("clicked", self._remove_companion)
        self.browser.add_suffix(self.browser_remove)
        group.add(self.browser)
        # Shown after Remove…: the one-line how-to, then where the copied address goes (D39.1).
        self.remove_help = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, visible=False)
        self.remove_help.append(caption(REMOVE_HOW_TO))
        self.remove_paste = caption("companion.local.extensionsPasteHint")
        self.remove_help.append(self.remove_paste)
        group.add(self.remove_help)
        self._removing = False
        self.companion_privacy = footnote(folder_text("companion.privacy.folder"))
        page.add(self.companion_privacy)
        self.render_browser()

    def _companion(self):
        """(state, connected, set up, names): the controller's view, else the broker's last answer."""
        controller = self.app.browser_connection
        available = self.app.browser_companion_available
        if controller and available:
            state = controller.snapshot()
            connected = state["phase"] == "connected"
            return state, connected, connected or bool(state.get("everConnected")), state["names"]
        names = self._snapshot.get("browserNames", []) if available else []
        connected = available and bool(self._snapshot.get("connectedBrowsers", self._snapshot.get("browsers")))
        return None, connected, connected, names

    def render_browser(self):
        from .browser_connection import add_text, state_text
        from .companion_bundle import store_listing_public

        state, connected, set_up, names = self._companion()
        if connected:
            title = (
                text("settings.browser.status.connected", browser=", ".join(names))
                if names
                else text("settings.browser.status.connectedGeneric")
            )
        elif state is None or (state["phase"] == "waiting" and not set_up):
            title = text("settings.browser.status.notSetUp")
        else:
            title = state_text(state)
        self.browser.set_title(title)
        set_dot(self.browser_dot, connected)
        self.browser_setup.set_visible(bool(state and state["phase"] == "failed"))
        # D-1162 (L-90): "Not set up" always has its action on the row, a neutral button. Without a
        # connection state yet it starts the two-step set-up (add Zirmeto to the browser, then Connect).
        not_set_up = state is None and self.app.browser_companion_available and not connected
        self.browser_add.set_visible(not_set_up or bool(state and state["phase"] in ("waiting", "needsBrowser")))
        self.browser_add.set_sensitive(not_set_up or bool(state and state["browser"]))
        browser = state.get("browser") if state else None
        # L-58: one "Add to {browser}" button; before the store listing is public it is D39's local add.
        self.browser_add.set_label(
            text("browser.state.addGeneric")
            if not_set_up
            else text("companion.addTo", browser=browser.name)
            if browser and store_listing_public()
            else add_text(state)
        )
        self.browser_add_local.set_visible(bool(state and store_listing_public() and not connected))
        self.browser_add_local.set_sensitive(bool(state and state["browser"]))
        self.browser_remove.set_visible(connected)
        self.browser_remove.set_sensitive(not self._removing)
        if not connected:
            self.remove_help.set_visible(False)
        self.render_browser_meetings(title, connected, set_up)

    def _add_companion(self, *_args):
        state, _connected, _set_up, _names = self._companion()
        if state is None:
            self.app.on_companion_setup(parent=self)
        else:
            self.app.on_companion_add(parent=self)

    def render_browser_meetings(self, title, connected, set_up):
        # D107 §1: connected, a green dot and "Connected to Chrome" (no full stop) right of the heading.
        # D-1162 (L-90): otherwise the note under the title; never set up, "Needs the browser companion.
        # Set it up" and the switch greyed.
        self.browser_meetings_dot.set_visible(connected)
        self.browser_meetings_status.set_label(title if connected else "")
        self.browser_meetings_status.get_parent().set_visible(connected)
        self.browser_set_up.set_visible(not set_up)
        if connected:
            note = ""
        elif not set_up:
            link = GLib.markup_escape_text(self.browser_set_up.get_label())
            note = (
                f"{GLib.markup_escape_text(text('settings.recording.group.browser.note'))} "
                f'<a href="{SET_UP_LINK}">{link}</a>'
            )
        else:
            note = GLib.markup_escape_text(title)
        if note != (self.browser_meetings.get_description() or ""):
            self.browser_meetings.set_description(note or None)
            self._connect_note_link()
        self._browser_set_up = set_up
        self._sync_automatic()

    def _connect_note_link(self):
        """The group draws its note; its "Set it up" link opens Browser companion."""
        if self.browser_meetings_note is not None:
            return
        stack = [self.browser_meetings]
        while stack:
            widget = stack.pop()
            if isinstance(widget, Gtk.Label) and widget.get_use_markup() and SET_UP_LINK in widget.get_label():
                self.browser_meetings_note = widget
                widget.connect("activate-link", self._note_link)
                return
            child = widget.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()

    def _note_link(self, _label, uri):
        if uri != SET_UP_LINK:
            return False
        self.browser_set_up.emit("clicked")
        return True

    def _sync_automatic(self):
        self.automatic.set_sensitive(getattr(self, "_browser_set_up", False) and not self._writing)

    def _remove_companion(self, *_):
        """Copy the Extensions page address and open a new tab (D39.1); the person removes it there."""
        from . import companion

        state, _connected, _set_up, names = self._companion()
        browsers = list(getattr(self.app.browser_connection, "browsers", ()) or ())
        browser = next((b for b in browsers if b.name in names), state.get("browser") if state else None)
        self.remove_help.set_visible(True)
        self.remove_paste.set_visible(browser is not None)
        if browser is None or self._removing:
            return
        self.get_display().get_clipboard().set(companion.extensions_address(browser))
        self.add_toast(Adw.Toast.new(text("companion.local.extensionsCopied")))
        self._removing = True
        self.browser_remove.set_sensitive(False)

        def work():
            try:
                companion.check_browser_launch(companion.open_new_tab(browser))
            except Exception as problem:  # The address is copied; the person can open the browser.
                LOG.warning("Could not open the browser: %s", problem)
            GLib.idle_add(self._remove_opened)

        threading.Thread(target=work, name="ct-open-ext", daemon=True).start()

    def _remove_opened(self):
        self._removing = False
        if not self.closed:
            self.browser_remove.set_sensitive(True)
        return GLib.SOURCE_REMOVE

    def _show_folder(self):
        try:
            root = library_root()
        except OSError:
            self.render_folder()
            return
        future = self.executor.submit(root.mkdir, parents=True, exist_ok=True)

        def ready(result):
            def launch():
                if not self.closed and result.done():
                    try:
                        result.result()
                        Gtk.FileLauncher(file=Gio.File.new_for_path(str(root))).launch(
                            self.app.get_active_window(), None, None
                        )
                    except OSError:
                        LOG.exception("Could not open Library folder")
                return False

            GLib.idle_add(launch)

        future.add_done_callback(ready)

    def _choose_folder(self):
        self.app.choose_library_folder(self)

    def _automatic_changed(self, *_):
        if not self._updating:
            enabled = self.automatic.get_active()
            token = self.app.begin_auto_recording_change(enabled)
            self._request("configure", autoRecord=enabled, _preferenceToken=token)

    def _request(self, action="status", **values):
        if not self.app.browser_companion_available:
            self.render_browser()
            return
        if self.closed:
            return
        if self._future:
            if action != "status":
                self._queued = (action, values)
                self._writing = True
                self._sync_automatic()
            return
        if action != "status":
            self._writing = True
            self._sync_automatic()

        self._future = self.executor.submit(self._call, action, values)
        self._future.add_done_callback(lambda future: GLib.idle_add(self._received, future))

    def _call(self, action, values):
        values = dict(values)
        token = values.pop("_preferenceToken", None)
        result = None
        try:
            target = browser_service.ensure_service(
                self.service_path, cancelled=self.cancelled if action == "status" else None
            )
            with browser_service.connect(target, timeout=0.8) as connection, connection.makefile("rwb") as stream:
                browser_service.send_packet(stream, dict(role="app", action=action, **values))
                result = browser_service.read_packet(stream)
                if result is None or result.get("error"):
                    raise ValueError("Browser connection unavailable")
                return result
        finally:
            if token is not None:
                GLib.idle_add(self.app.finish_auto_recording_change, token, result)

    def _received(self, future):
        if not future.done():
            return False
        self._future = None
        if self.closed:
            return False
        try:
            self._snapshot = future.result()
        except (OSError, ValueError):
            LOG.exception("Could not update browser preferences")
        self._updating = True
        self.automatic.set_active(self._snapshot.get("autoRecord", False))
        self._writing = False
        self._updating = False
        if self.app.browser_connection:
            self.app.browser_connection.observe(self._snapshot)
        self.render_browser()
        if self._queued:
            (action, values), self._queued = self._queued, None
            self._request(action, **values)
        return False

    def refresh(self):
        if self.closed:
            return GLib.SOURCE_REMOVE
        shortcut = self.app.global_shortcut
        self.shortcut.set_subtitle(
            shortcut.trigger_description if shortcut else self.settings.get_string("record-shortcut-description")
        )
        self.change_shortcut.set_sensitive(
            shortcut is None
            or shortcut.closed
            or bool(shortcut.error)
            or (shortcut.bound and shortcut.configure_supported)
        )
        mover = self.app.library_relocator
        self.render_moves(mover.state, moving=mover.running, error=mover._error)
        self.render_browser()
        self.browser_meetings.set_visible(self.app.browser_companion_available)
        self.refresh_library()
        self.refresh_test()
        return GLib.SOURCE_CONTINUE

    def _pushed(self, snapshot):
        if self.closed or self._future or self._writing:
            return
        self._snapshot = snapshot
        self._updating = True
        self.automatic.set_active(snapshot.get("autoRecord", False))
        self._updating = False
        self.render_browser()

    def refresh_test(self, *_):
        allowed = self.app.can_test_recording()
        self.test_row.set_sensitive(allowed)
        self.test_button.set_sensitive(allowed)

    def render_folder(self):
        # D107 §1: the card is the folder ("Music › Zirmeto") over its meetings and size.
        from .library_location import existing_defaults

        if hasattr(self, "companion_privacy"):
            self.companion_privacy.label.set_label(folder_text("companion.privacy.folder"))
        try:
            active = library_root()
            self.folder.set_title(path_caption(active))
        except OSError as error:
            self.folder.set_title(text("errors.libraryOffline.line"))
            self.folder.set_subtitle(str(error))
            return
        try:
            others = [path for path in existing_defaults() if path != active and path.is_dir()]
        except OSError:
            others = []
        if list(self.other_folders) != others:
            for row in self.other_folders.values():
                self.folder_group.remove(row)
            self.other_folders.clear()
            for path in others:
                row = Adw.ActionRow(title=path_caption(path), use_markup=False)
                show = Gtk.Button(label=text("settings.library.show"), valign=Gtk.Align.CENTER)
                show.connect(
                    "clicked",
                    lambda _, path=path: Gtk.FileLauncher(file=Gio.File.new_for_path(str(path))).launch(
                        self.get_root(), None, None
                    ),
                )
                row.add_suffix(show)
                self.folder_group.add(row)
                self.other_folders[path] = row
        if getattr(self, "_moving", False):
            self.folder.set_subtitle(text("settings.library.move.moving"))
            return
        self.folder.set_subtitle(self.library_stats or "")

    def render_moves(self, state, *, moving=False, error=None):
        self._moving = moving
        self.render_folder()
        self.move.set_sensitive(not moving)
        for row in self._move_rows:
            self.move_lines.remove(row)
        self._move_rows = []
        entries = state["pending"] if state else []
        waiting = sum(entry["state"] == "waiting" for entry in entries)
        if waiting:
            row = Adw.ActionRow(title=plural("settings.library.move.waiting", waiting), use_markup=False)
            self.move_lines.add(row)
            self._move_rows.append(row)
        folders = {}
        for entry in entries:
            if entry["state"] == "failed":
                folder = Path(entry["source"]).parent
                folders[folder] = folders.get(folder, 0) + 1
        if error:
            folders[error["folder"]] = error["count"]
        for folder, count in folders.items():
            row = Adw.ActionRow(
                title=plural("settings.library.move.failed", count, folder=path_caption(folder)),
                use_markup=False,
                css_classes=["warning"],
            )
            retry = Gtk.Button(label=text("common.tryAgain"), valign=Gtk.Align.CENTER, sensitive=not moving)
            retry.connect("clicked", lambda *_: self.app.library_relocator.retry())
            row.add_suffix(retry)
            self.move_lines.add(row)
            self._move_rows.append(row)
        self.move_lines.set_visible(bool(self._move_rows))

    def do_snapshot(self, snapshot):
        self._cairo_shadows.snapshot(self, snapshot)

    def _closed(self, *_):
        self.closed = True
        self.cancelled.set()
        # Preserve the last explicit toggle even when the initial status read
        # has not returned yet. Closing cancels observation, not that choice.
        if self._queued:
            (action, values), self._queued = self._queued, None
            self.executor.submit(self._call, action, values)
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        self._unlisten()
        if self._test_handler:
            self.app.sound_check.disconnect(self._test_handler)
            self._test_handler = 0
        if getattr(self, "saved_voices_page", None):
            self.saved_voices_page.shutdown()
        self.executor.shutdown(wait=False)
        self._stats_executor.shutdown(wait=False)
