# SPDX-License-Identifier: GPL-3.0-or-later
"""Native local-summary preview controls."""

import re

from gi.repository import Adw, GLib, Gtk, Pango

from . import summary, summary_models, summary_service
from .strings import text


def model_group(service):
    tiers = summary_models.TIERS
    ids = ["auto", *(t["id"] for t in tiers)]
    group = Adw.PreferencesGroup(title=text("summary.title"), description=text("summary.unpublished"))
    row = Adw.ComboRow(
        title=text("details.writing.model"),
        model=Gtk.StringList.new([text("summary." + key.replace("low-ram", "lowRam")) for key in ids]),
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
    request = 0

    def update(*_args):
        nonlocal request, target
        if service.closed:
            return
        request += 1
        sequence = request
        tier = ids[row.get_selected()]
        if tier != service.tier:
            service.settings.set_string("summary-tier", tier)
            service.download_error = None
            service.errors.clear()
            service.changed()
        downloading, error = service.snapshot()
        target = None
        row.set_sensitive(not downloading)
        button.set_sensitive(bool(downloading))
        button.set_label(text("common.cancel" if downloading else "models.download"))
        spinner.set_spinning(bool(downloading))
        group.set_description("")
        if downloading:
            status.set_title(text("summary.downloading"))
            return
        status.set_title("…")

        def ready(future):
            nonlocal target
            if service.closed or sequence != request or tier != service.tier:
                return
            model, reason, target = future.result() if not future.exception() else (None, "failed", None)
            reason = error or reason
            status.set_title(text("summary." + reason) if reason else text("models.status.downloaded"))
            button.set_sensitive(bool(target))
            if not target and not model and reason == "missing":
                group.set_description(text("summary.unpublished"))

        future = service.models.submit(
            summary_models.inspect_models, service.weights, tier, service.version, service.download_cancel
        )
        future.add_done_callback(lambda f: service.dispatch(ready, f))

    def clicked(*_):
        if service.downloading:
            service.cancel_download()
        else:
            service.download(target)

    def mapped(*_):
        service.listeners.add(update)
        update()

    group.connect("map", mapped)
    group.connect("unmap", lambda *_: service.listeners.discard(update))
    button.connect("clicked", clicked)
    row.connect("notify::selected", update)
    return group


class SummaryPanel(Gtk.Expander):
    def __init__(self, page, service):
        super().__init__(label=text("summary.title"), margin_start=16, margin_end=16, margin_bottom=6)
        self.page = page
        self.service = service
        self.markdown = None
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.set_child(content)
        actions = self.actions = Gtk.Box(spacing=8)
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
        editable = not self.page.window._external_meeting and meeting.metadata_editable
        self.set_visible(editable or bool(meeting.local_summary))
        self.actions.set_visible(editable)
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
        for block in summary.parse(self.markdown, item_links=True):
            line = block.markup
            if block.kind == "heading":
                line = f"\n<b>{line}</b>"
            elif block.kind == "item":
                line = {None: "• ", False: "☐ ", True: "☑ "}[block.checked] + line
            lines.append(line)
        markup = "\n".join(lines).strip()
        try:
            # Gtk.Label understands links in addition to the Pango vocabulary.
            Pango.parse_markup(re.sub(r'<a href="seek:\d+">|</a>', "", markup), -1, "\x00")
        except GLib.Error:
            self.body.set_text(self.markdown)
        else:
            self.body.set_markup(markup)


def title_group(service, ask_remove):
    from .settings_dialog import remove_style
    from .ux_formats import size

    name = "Qwen3.5 0.8B"
    pin = summary_models.PINS[summary_models.TITLE_ID]["files"][summary_models.TITLE["filename"]]
    group = Adw.PreferencesGroup(title=text("titles.name"))
    row = Adw.ActionRow(title=name, use_markup=False)
    button = Gtk.Button(label=text("models.download"), sensitive=False, valign=Gtk.Align.CENTER)
    spinner = Gtk.Spinner()
    row.add_suffix(spinner)
    row.add_suffix(button)
    group.add(row)
    present = False
    sequence = 0

    def update(*_):
        nonlocal sequence
        if service.closed:
            return
        sequence += 1
        request = sequence
        busy, error = service.snapshot()
        remove_style(button, False)
        spinner.set_spinning(True)
        button.set_sensitive(bool(busy) and not service.removing)
        if busy:
            button.set_label(text("models.remove" if service.removing else "common.cancel"))
            row.set_subtitle("…" if service.removing else text("models.downloading.a11y", model=name))
            return

        def ready(future):
            nonlocal present
            if service.closed or request != sequence:
                return
            spinner.stop()
            if future.exception():
                row.set_subtitle(text("summary.busy"))
                return
            status = future.result()
            present = status.present
            reason = status.reason
            if error and (present or not reason):
                reason = "titles.disk" if error == "insufficientDisk" else error if "." in error else "summary." + error
            caption = size(pin["size"]) if present else text("format.size.download", size=size(pin["downloadBytes"]))
            if reason or present:
                caption = text("models.statusWithSize", status=text(reason or "models.status.downloaded"), size=caption)
            row.set_subtitle(caption)
            button.set_label(text("models.remove" if present else "models.download"))
            remove_style(button, present)
            button.set_sensitive(present or not status.reason)

        future = service.models.submit(
            summary_models.title_status, service.weights, service.version, service.download_cancel
        )
        future.add_done_callback(lambda f: service.dispatch(ready, f))

    def clicked(*_):
        if service.downloading:
            service.cancel_download()
        elif present:
            ask_remove(name, pin["size"], service.remove_title)
        else:
            service.download(summary_models.TITLE_ID)

    def mapped(*_):
        service.listeners.add(update)
        update()

    group.connect("map", mapped)
    group.connect("unmap", lambda *_: service.listeners.discard(update))
    button.connect("clicked", clicked)
    return group
