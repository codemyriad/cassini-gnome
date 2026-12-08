# SPDX-License-Identifier: GPL-3.0-or-later
"""D116 (D-1292): the collapsible "{count} marked moments" card above the transcript.

Hidden with no moments. Each row is the moment's time (tabular digits) and a
one-line preview of who speaks there and what they say; clicking it seeks
there, and its remove button deletes the moment by id. Rows are rebuilt only
when the moments, the words or the speaker names change.
"""

from gi.repository import Gtk, Pango

from . import moments
from .strings import plural, text

# The list scrolls past this height, so a long list never pushes the transcript away.
MAX_LIST_HEIGHT = 196


class MomentsCard(Gtk.Box):
    def __init__(self, *, on_seek, on_remove, clock):
        super().__init__(
            orientation=Gtk.Orientation.VERTICAL,
            css_classes=["moments-card"],
            visible=False,
            accessible_role=Gtk.AccessibleRole.GROUP,
        )
        self._on_seek, self._on_remove, self._clock = on_seek, on_remove, clock
        self._signature = None
        self._index = None
        self.items = []
        self.rows = []
        heading = Gtk.Box(spacing=8)
        self.icon = Gtk.Image(
            icon_name="user-bookmarks-symbolic",
            pixel_size=14,
            css_classes=["moments-card-icon"],
            accessible_role=Gtk.AccessibleRole.PRESENTATION,
        )
        heading.append(self.icon)
        self.heading = Gtk.Label(xalign=0, hexpand=True, css_classes=["moments-card-heading"])
        heading.append(self.heading)
        self.chevron = Gtk.Image(icon_name="pan-down-symbolic", accessible_role=Gtk.AccessibleRole.PRESENTATION)
        heading.append(self.chevron)
        self.toggle = Gtk.ToggleButton(child=heading, active=True, css_classes=["flat", "moments-card-toggle"])
        self.toggle.set_tooltip_text(text("moments.card.toggle.a11y"))
        self.toggle.connect("toggled", self._toggled)
        self.append(self.toggle)
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["moments-card-list"])
        self.scroller = Gtk.ScrolledWindow(
            child=self.list,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_height=True,
            max_content_height=MAX_LIST_HEIGHT,
        )
        self.revealer = Gtk.Revealer(child=self.scroller, reveal_child=True)
        self.append(self.revealer)
        self._toggled(self.toggle)

    def _toggled(self, toggle):
        expanded = toggle.get_active()
        self.revealer.set_reveal_child(expanded)
        self.chevron.set_from_icon_name("pan-down-symbolic" if expanded else "pan-end-symbolic")

    @property
    def expanded(self):
        return self.toggle.get_active()

    def update(self, meeting, items=None):
        """Show `items` (default: the meeting's stored moments) for `meeting`."""
        items = moments.items(meeting.metadata if items is None else items)
        names = tuple((s.id, s.name) for s in meeting.speakers)
        signature = (tuple((m.get("id"), m["atMs"]) for m in items), id(meeting.words), names, meeting.duration_ms)
        if signature == self._signature:
            return
        self._signature = signature
        # Built once per transcript, and only when there is a moment to preview (BUG-CLASSES #1, #2).
        if items and (self._index is None or self._index.words is not meeting.words):
            self._index = moments.WordIndex(meeting.words)
        self.items = items
        self.set_visible(bool(items))
        heading = plural("moments.card.heading", len(items), count=len(items))
        self.heading.set_label(heading)
        self.toggle.update_property([Gtk.AccessibleProperty.LABEL], [heading + ", " + text("moments.card.toggle.a11y")])
        self.update_property([Gtk.AccessibleProperty.LABEL], [heading])
        for row in self.rows:
            self.list.remove(row)
        self.rows = [self._row(meeting, moment) for moment in items]
        for row in self.rows:
            self.list.append(row)

    def _row(self, meeting, moment):
        at_ms = moment["atMs"]
        position = self._clock(at_ms)
        speaker, words = self._index.preview(at_ms, lambda identifier: meeting.speaker_for(identifier).name)
        row = Gtk.Box(spacing=4, css_classes=["moments-card-row"])
        content = Gtk.Box(spacing=12)
        content.append(
            Gtk.Label(label=position, css_classes=["moments-card-time", "numeric"], valign=Gtk.Align.BASELINE)
        )
        preview = Gtk.Label(
            xalign=0,
            hexpand=True,
            ellipsize=Pango.EllipsizeMode.END,
            single_line_mode=True,
            css_classes=["moments-card-preview"],
            valign=Gtk.Align.BASELINE,
        )
        label = moments.label_of(moment)
        parts = [part for part in (speaker, label or words) if part]
        preview.set_label(" · ".join(parts))
        content.append(preview)
        seek = Gtk.Button(child=content, hexpand=True, css_classes=["flat", "moments-card-seek"])
        seek_name = text("moments.seek.a11y", position=position)
        seek.update_property([Gtk.AccessibleProperty.LABEL], [seek_name])
        if parts:
            seek.update_property([Gtk.AccessibleProperty.DESCRIPTION], [" · ".join(parts)])
        seek.set_tooltip_text(seek_name)
        seek.connect("clicked", lambda *_: self._on_seek(at_ms))
        row.append(seek)
        remove = Gtk.Button(
            icon_name="window-close-symbolic",
            tooltip_text=text("moments.remove"),
            valign=Gtk.Align.CENTER,
            css_classes=["flat", "circular", "moments-card-remove"],
        )
        remove.update_property([Gtk.AccessibleProperty.LABEL], [text("moments.remove") + ", " + position])
        remove.connect("clicked", lambda *_: self._on_remove(moment.get("id"), at_ms))
        row.append(remove)
        row._moment = moment
        row._seek, row._remove, row._preview = seek, remove, preview
        return row
