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

D118 (D-1368): each line shows who speaks in a fixed-width chip between its
time and its words (HARMONY §3.1): its track's name at once (Tier 1), then
"Speaker n" and a saved voice's name as the live speakers arrive (Tier 2). A
chip repeated from the line above is kept but transparent, and relabelling
only changes chip text and colour, so nothing reflows: the scroll position,
any selection and the rows themselves stay put.
"""

from bisect import bisect_right

from gi.repository import Gtk, Pango

from . import ux_formats as fmt
from .live_speakers import speaker_label
from .strings import text

MAX_ROWS = 300
# Named speakers take speaker-1..speaker-6 in order of first appearance; provisional ones speaker-0.
SPEAKER_COLOURS = 6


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
        self._speakers = None  # LiveSpeakersSnapshot the chips were labelled from
        self._speaker_revision = None
        self._colours = {}  # speaker key -> colour slot 1..6, by first appearance

    @property
    def lines(self):
        """The shown lines as (time, text), in order (tests and accessibility checks)."""
        return [(row.time_label.get_label(), row.text_label.get_label()) for row in self._shown]

    @property
    def speakers(self):
        """Each shown line's speaker chip text, and whether it repeats the line above (tests)."""
        return [(row.speaker_label.get_label(), row.repeat) for row in self._shown]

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
        self._speakers = None
        self._speaker_revision = None
        self._colours.clear()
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
        relabel = self._take_speakers(source, directory)
        changed = False
        # Newest first: once the view is full, anything older than every shown line is skipped
        # before a widget is built for it.
        for segment in sorted(segments, reverse=True)[:MAX_ROWS]:
            changed |= self._insert(segment)
        if relabel or changed:
            # Bounded by MAX_ROWS: chip text and colour only, never a row rebuilt.
            self._label_rows()
        self.set_visible(bool(self._shown))
        return changed or relabel

    def _take_speakers(self, source, directory):
        """Adopt a newer live speaker snapshot; True when the chips must be relabelled."""
        live_speakers = getattr(source, "live_speakers", None)
        if live_speakers is None:
            return False
        found = live_speakers(directory, self._speaker_revision)
        if found is None:
            return False
        serial, snapshot = found
        self._speakers = snapshot
        self._speaker_revision = (serial, snapshot.revision)
        return True

    def _colour(self, label):
        if label.provisional:
            return 0
        if label.key not in self._colours:
            self._colours[label.key] = len(self._colours) % SPEAKER_COLOURS + 1
        return self._colours[label.key]

    def _label_rows(self):
        previous = None
        for row in self._shown:
            label = speaker_label(row.segment, self._speakers)
            if row.speaker_label.get_label() != label.text:
                row.speaker_label.set_label(label.text)
            colour = self._colour(label)
            if colour != row.colour:
                if row.colour is not None:
                    row.speaker_label.remove_css_class(f"live-transcript-speaker-{row.colour}")
                row.speaker_label.add_css_class(f"live-transcript-speaker-{colour}")
                row.colour = colour
            repeat = label.key == previous
            if repeat != row.repeat:
                if repeat:
                    row.speaker_label.add_css_class("live-transcript-speaker-repeat")
                else:
                    row.speaker_label.remove_css_class("live-transcript-speaker-repeat")
                row.repeat = repeat
            previous = label.key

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
        row.segment = segment
        row.colour = None
        row.repeat = False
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
        # D118: fixed width and one line, so a relabel never changes the row's height.
        row.speaker_label = Gtk.Label(
            label="",
            xalign=0,
            yalign=0,
            valign=Gtk.Align.START,
            width_chars=12,
            max_width_chars=12,
            ellipsize=Pango.EllipsizeMode.END,
            single_line_mode=True,
            css_classes=["live-transcript-speaker"],
        )
        row.append(row.time_label)
        row.append(row.speaker_label)
        row.append(row.text_label)
        return row
