# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1283: “Transcript so far” while a meeting records, and until its transcript arrives.

One line per recognised segment, at its session time, in session order. It
reads only what arrived since its last read (LiveTranscripts.since), so each
update costs the new lines, not the meeting. It follows the newest line while
the reader is at the bottom and stays put once they scroll up.

The recording view keeps the newest MAX_ROWS lines and never builds more
than MAX_ROWS rows per refresh: it asks the store for a bounded snapshot, so
opening a long recording costs MAX_ROWS rows, not the meeting. The whole
transcript comes with Stop's transcription.
"""

from bisect import bisect_right

from gi.repository import Gtk, Pango

from . import ux_formats as fmt
from .strings import text

MAX_ROWS = 300


class LiveTranscriptView(Gtk.Box):
    def __init__(self, *, max_content_height=-1, **kwargs):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, visible=False, **kwargs)
        self.add_css_class("live-transcript")
        self.heading = Gtk.Label(
            label=text("transcribing.transcriptSoFar"),
            xalign=0,
            css_classes=["live-transcript-heading"],
            accessible_role=Gtk.AccessibleRole.HEADING,
        )
        self.append(self.heading)
        self.rows = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=6,
            css_classes=["live-transcript-rows"],
            accessible_role=Gtk.AccessibleRole.GROUP,
        )
        # A widget-list LABELLED_BY relation does not marshal under this PyGObject: name the group.
        self.rows.update_property([Gtk.AccessibleProperty.LABEL], [text("transcribing.transcriptSoFar")])
        bounded = max_content_height > 0
        self.scroller = Gtk.ScrolledWindow(
            child=self.rows,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_height=bounded,
            max_content_height=max_content_height,
            vexpand=not bounded,
        )
        self.append(self.scroller)
        self._vadj = self.scroller.get_vadjustment()
        self._follow = True
        self._vadj.connect("value-changed", self._on_scrolled)
        self._vadj.connect("notify::upper", self._on_grown)
        self._cursor = None
        self._order = []  # (session_ms, track) of each shown row, ascending
        self._shown = []  # the row widgets, in the same order

    @property
    def lines(self):
        """The shown lines as (time, text), in order (tests and accessibility checks)."""
        return [(row.time_label.get_label(), row.text_label.get_label()) for row in self._shown]

    def _on_scrolled(self, adjustment):
        bottom = adjustment.get_upper() - adjustment.get_page_size()
        self._follow = adjustment.get_value() >= bottom - 2

    def _on_grown(self, adjustment, _pspec):
        if self._follow:
            adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())

    def clear(self):
        while child := self.rows.get_first_child():
            self.rows.remove(child)
        self._order.clear()
        self._shown.clear()
        self._cursor = None
        self._follow = True
        self.set_visible(False)

    def refresh(self, source, directory):
        """Show what *source* (a TranscriptionQueue) has for *directory* since the last refresh."""
        live_since = getattr(source, "live_since", None) if source is not None else None
        if live_since is None or directory is None:
            if self._shown:
                self.clear()
            return False
        # Bounded snapshot: never more than MAX_ROWS segments per read, however long the
        # recording (an open or a page switch must not build rows only to drop them).
        segments, cursor, reset = live_since(directory, self._cursor, MAX_ROWS)
        if reset and self._shown:
            self.clear()
        self._cursor = cursor
        changed = False
        # Newest first: once the view is full, anything older than every shown line is skipped
        # before a widget is built for it.
        for segment in sorted(segments, reverse=True)[:MAX_ROWS]:
            changed |= self._insert(segment)
        self.set_visible(bool(self._shown))
        return changed

    def _insert(self, segment):
        position_key = (segment.session_ms, segment.track)
        index = bisect_right(self._order, position_key)
        if len(self._shown) >= MAX_ROWS and index == 0:
            return False  # Older than every line still shown.
        row = self._row(segment)
        if index == 0:
            self.rows.prepend(row)
        else:
            self.rows.insert_child_after(row, self._shown[index - 1])
        self._order.insert(index, position_key)
        self._shown.insert(index, row)
        while len(self._shown) > MAX_ROWS:
            self.rows.remove(self._shown.pop(0))
            self._order.pop(0)
        return True

    @staticmethod
    def _row(segment):
        row = Gtk.Box(spacing=12, css_classes=["live-transcript-row"])
        row.time_label = Gtk.Label(
            label=fmt.meeting_position(segment.session_ms, None),
            xalign=0,
            yalign=0,
            valign=Gtk.Align.START,
            css_classes=["live-transcript-time"],
        )
        row.text_label = Gtk.Label(
            label=segment.text,
            xalign=0,
            yalign=0,
            hexpand=True,
            wrap=True,
            wrap_mode=Pango.WrapMode.WORD_CHAR,
            css_classes=["live-transcript-text"],
        )
        row.append(row.time_label)
        row.append(row.text_label)
        return row
