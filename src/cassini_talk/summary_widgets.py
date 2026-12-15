# SPDX-License-Identifier: GPL-3.0-or-later
"""Native local-summary preview controls."""

import re
from concurrent.futures import CancelledError

from gi.repository import Adw, GLib, Gtk, Pango

from . import summary, summary_models, summary_service
from .strings import text


def model_group(service):
    tiers = summary_models.TIERS
    ids = ["auto", *(t["id"] for t in tiers)]
    group = Adw.PreferencesGroup(title=text("mac.legacy.summary"), description=text("summary.unpublished"))
    row = Adw.ComboRow(
        title=text("summary.model"),
        model=Gtk.StringList.new([text("common.autoTag"), *ids[1:]]),
        selected=ids.index(service.tier),
    )
    group.add(row)
    status = Adw.ActionRow(subtitle_selectable=True, use_markup=False)
    button = Gtk.Button(label=text("models.download"), sensitive=False, valign=Gtk.Align.CENTER)
    spinner = Gtk.Spinner()
    status.add_suffix(spinner)
    status.add_suffix(button)
    group.add(status)
    target = None
    downloading = False

    def update(*_args):
        tier = ids[row.get_selected()]
        if tier != service.tier:
            service.settings.set_string("summary-tier", tier)
            service.errors.clear()
            service.changed()
        status.set_title("…")
        status.set_subtitle(str(service.weights))
        button.set_sensitive(False)

        def ready(future):
            nonlocal target
            if service.closed or tier != service.tier:
                return
            model, reason, target = future.result() if not future.exception() else (None, "failed", None)
            status.set_title(text("summary." + reason) if reason else model["id"])
            button.set_sensitive(bool(target))
            group.set_description(target or ("" if model else text("summary.unpublished")))

        future = service.worker.submit(
            summary_models.inspect_models, service.weights, tier, service.version, service.download_cancel
        )
        future.add_done_callback(lambda f: service.dispatch(ready, f))

    def finished(future):
        nonlocal downloading
        if service.closed:
            return
        downloading = False
        service.download_cancel.clear()
        spinner.stop()
        row.set_sensitive(True)
        button.set_label(text("models.download"))
        error = future.exception()
        if error and not isinstance(error, CancelledError):
            status.set_title(text("summary." + summary_models.download_error(error)))
            return
        service.errors.clear()
        service.changed()
        update()

    def clicked(*_):
        nonlocal downloading
        if downloading:
            service.download_cancel.set()
            return
        downloading = True
        service.download_cancel.clear()
        spinner.start()
        row.set_sensitive(False)
        button.set_label(text("common.cancel"))
        future = service.worker.submit(
            summary_models.download, service.weights, service.version, target, service.download_cancel
        )
        future.add_done_callback(lambda f: service.dispatch(finished, f))

    button.connect("clicked", clicked)
    row.connect("notify::selected", update)
    update()
    return group


class SummaryPanel(Gtk.Expander):
    def __init__(self, page, service):
        super().__init__(label=text("mac.legacy.summary"), margin_start=16, margin_end=16, margin_bottom=6)
        self.page = page
        self.service = service
        self.markdown = None
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.set_child(content)
        actions = Gtk.Box(spacing=8)
        self.spinner = Gtk.Spinner()
        self.status = Gtk.Label(wrap=True, xalign=0, hexpand=True)
        self.button = Gtk.Button(valign=Gtk.Align.CENTER)
        self.button.connect("clicked", self._clicked)
        for widget in (self.spinner, self.status, self.button):
            actions.append(widget)
        content.append(actions)
        self.body = Gtk.Label(selectable=True, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0)
        self.body.connect("activate-link", self._seek)
        self.scroll = Gtk.ScrolledWindow(
            max_content_height=220,
            propagate_natural_height=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            child=self.body,
        )
        content.append(self.scroll)

    def _seek(self, _label, uri):
        if uri.startswith("seek:") and uri[5:].isdigit():
            self.page.seek_to(int(uri[5:]))
        return True

    def _clicked(self, *_args):
        directory = self.page.meeting.directory
        if directory in self.service.jobs:
            self.service.cancel(directory)
        else:
            self.service.start(directory)

    def refresh(self):
        meeting = self.page.meeting
        directory = meeting.directory
        running = directory in self.service.jobs
        self.set_visible(not self.page.window._external_meeting and meeting.metadata_editable)
        action, reason, enabled = summary_service.controls(meeting, running, self.service.errors.get(directory))
        self.button.set_label(text(action))
        self.button.set_sensitive(enabled)
        self.spinner.set_visible(running)
        self.spinner.set_spinning(running)
        self.status.set_label(text("summary." + reason) if reason else "")
        if self.markdown == meeting.local_summary:
            return
        self.markdown = meeting.local_summary
        self.scroll.set_visible(bool(self.markdown))
        lines = []
        for block in summary.parse(self.markdown):
            line = block.markup
            if block.kind == "heading":
                line = f"\n<b>{line}</b>"
            elif block.kind == "item":
                line = "• " + line
            lines.append(line)
        markup = "\n".join(lines).strip()
        try:
            # Gtk.Label understands links in addition to the Pango vocabulary.
            Pango.parse_markup(re.sub(r'<a href="seek:\d+">|</a>', "", markup), -1, "\x00")
        except GLib.Error:
            self.body.set_text(self.markdown)
        else:
            self.body.set_markup(markup)
