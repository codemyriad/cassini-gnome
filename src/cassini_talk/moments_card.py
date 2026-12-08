# SPDX-License-Identifier: GPL-3.0-or-later
"""D116 (D-1292): the collapsible "{count} marked moments" card above the transcript.

Hidden with no moments. Each row is the moment's time (tabular digits) and a
one-line preview of who speaks there and what they say; clicking it seeks
there, and its remove button deletes the moment by id.

BUG-CLASSES #1/#2: the list is a Gtk.ListView over a lazy list model, so the
main thread builds widgets only for the rows on screen (none while collapsed).
A change of moments is applied as one items-changed splice of the part that
differs, and the per-transcript preview index is built on a worker thread;
rows show their preview once it lands.
"""

from concurrent.futures import ThreadPoolExecutor

from gi.repository import Gio, GLib, GObject, Gtk, Pango

from . import moments
from .strings import plural, text

# The list scrolls past this height, so a long list never pushes the transcript away.
MAX_LIST_HEIGHT = 196

# One worker, shared by every card: index builds for a superseded transcript are dropped on arrival.
_INDEX_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cassini-moments")


def moment_key(moment):
    return moment.get("id"), moment["atMs"]


def changed_span(old, new):
    """(position, removed, added): the one splice that turns key list `old` into `new` (linear)."""
    limit = min(len(old), len(new))
    start = 0
    while start < limit and old[start] == new[start]:
        start += 1
    end = 0
    while end < limit - start and old[-1 - end] == new[-1 - end]:
        end += 1
    return start, len(old) - start - end, len(new) - start - end


class MomentItem(GObject.Object):
    __gtype_name__ = "CassiniMomentItem"

    def __init__(self, moment):
        super().__init__()
        self.moment = moment


class MomentsModel(GObject.Object, Gio.ListModel):
    """The card's moments as a Gio.ListModel; items are made only when a row asks for them."""

    __gtype_name__ = "CassiniMomentsModel"

    def __init__(self):
        super().__init__()
        self.moments = []
        self.keys = []

    def do_get_item_type(self):
        return MomentItem.__gtype__

    def do_get_n_items(self):
        return len(self.moments)

    def do_get_item(self, position):
        if 0 <= position < len(self.moments):
            return MomentItem(self.moments[position])
        return None

    def replace(self, items):
        """Show `items` (sorted by atMs), announcing only the span that changed. Returns that span."""
        keys = [moment_key(moment) for moment in items]
        position, removed, added = changed_span(self.keys, keys)
        self.moments, self.keys = items, keys
        if removed or added:
            self.items_changed(position, removed, added)
        return position, removed, added


class MomentsCard(Gtk.Box):
    def __init__(self, *, on_seek, on_remove, clock, executor=None):
        super().__init__(
            orientation=Gtk.Orientation.VERTICAL,
            css_classes=["moments-card"],
            visible=False,
            accessible_role=Gtk.AccessibleRole.GROUP,
        )
        self._on_seek, self._on_remove, self._clock = on_seek, on_remove, clock
        self._executor = executor or _INDEX_EXECUTOR
        self._signature = None
        self._meeting = None
        self._index = None
        self._index_words = None
        self._previews = {}
        self._bound = set()
        self.model = MomentsModel()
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
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup_row)
        factory.connect("bind", self._bind_row)
        factory.connect("unbind", self._unbind_row)
        self.list = Gtk.ListView(
            model=Gtk.NoSelection(model=self.model),
            factory=factory,
            css_classes=["moments-card-list"],
        )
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

    @property
    def items(self):
        return self.model.moments

    @property
    def rows(self):
        """The row widgets built right now (the visible ones), in time order."""
        return sorted(self._bound, key=lambda row: row._list_item.get_position())

    @property
    def index_ready(self):
        return self._index is not None and self._index.words is self._index_words

    def update(self, meeting, items=None):
        """Show `items` (default: the meeting's stored moments) for `meeting`."""
        items = moments.items(meeting.metadata if items is None else items)
        names = tuple((s.id, s.name) for s in meeting.speakers)
        context = (id(meeting.words), names, meeting.duration_ms)
        signature = (tuple(moment_key(m) for m in items), context)
        if signature == self._signature:
            return
        context_changed = self._signature is None or self._signature[1] != context
        self._signature = signature
        self._meeting = meeting
        if context_changed:
            self._previews = {}
        if items and self._index_words is not meeting.words:
            self._build_index(meeting.words)
        self.set_visible(bool(items))
        heading = plural("moments.card.heading", len(items), count=len(items))
        self.heading.set_label(heading)
        self.toggle.update_property([Gtk.AccessibleProperty.LABEL], [heading + ", " + text("moments.card.toggle.a11y")])
        self.update_property([Gtk.AccessibleProperty.LABEL], [heading])
        self.model.replace(items)
        if context_changed:
            self._refresh_bound()

    def _build_index(self, words):
        """Sort the transcript for previews on the worker; only the newest transcript's index is kept."""
        self._index_words, self._index = words, None
        future = self._executor.submit(moments.WordIndex, words)
        future.add_done_callback(lambda f: GLib.idle_add(self._index_built, f, words))

    def _index_built(self, future, words):
        if words is not self._index_words:
            return GLib.SOURCE_REMOVE
        try:
            self._index = future.result()
        except Exception:  # noqa: BLE001 - rows keep their time without a preview; never raise in idle.
            return GLib.SOURCE_REMOVE
        self._previews = {}
        self._refresh_bound()
        return GLib.SOURCE_REMOVE

    def _refresh_bound(self):
        for row in self._bound:
            self._fill(row)

    def _preview_parts(self, moment):
        key = moment_key(moment)
        parts = self._previews.get(key)
        if parts is None:
            label = moments.label_of(moment)
            if not self.index_ready:
                return [label] if label else []
            meeting = self._meeting
            speaker, words = self._index.preview(
                moment["atMs"], lambda identifier: meeting.speaker_for(identifier).name
            )
            parts = self._previews[key] = [part for part in (speaker, label or words) if part]
        return parts

    def _setup_row(self, _factory, list_item):
        list_item.set_activatable(False)
        list_item.set_focusable(False)
        row = Gtk.Box(spacing=4, css_classes=["moments-card-row"])
        content = Gtk.Box(spacing=12)
        row._time = Gtk.Label(css_classes=["moments-card-time", "numeric"], valign=Gtk.Align.BASELINE)
        content.append(row._time)
        row._preview = Gtk.Label(
            xalign=0,
            hexpand=True,
            ellipsize=Pango.EllipsizeMode.END,
            single_line_mode=True,
            css_classes=["moments-card-preview"],
            valign=Gtk.Align.BASELINE,
        )
        content.append(row._preview)
        row._seek = Gtk.Button(child=content, hexpand=True, css_classes=["flat", "moments-card-seek"])
        row._seek.connect("clicked", lambda *_: row._moment is not None and self._on_seek(row._moment["atMs"]))
        row.append(row._seek)
        row._remove = Gtk.Button(
            icon_name="window-close-symbolic",
            tooltip_text=text("moments.remove"),
            valign=Gtk.Align.CENTER,
            css_classes=["flat", "circular", "moments-card-remove"],
        )
        row._remove.connect(
            "clicked",
            lambda *_: row._moment is not None and self._on_remove(row._moment.get("id"), row._moment["atMs"]),
        )
        row.append(row._remove)
        row._moment, row._list_item = None, list_item
        list_item.set_child(row)

    def _bind_row(self, _factory, list_item):
        row = list_item.get_child()
        row._moment = list_item.get_item().moment
        row._list_item = list_item
        self._bound.add(row)
        self._fill(row)

    def _unbind_row(self, _factory, list_item):
        row = list_item.get_child()
        self._bound.discard(row)
        row._moment = None

    def _fill(self, row):
        moment = row._moment
        if moment is None or self._meeting is None:
            return
        position = self._clock(moment["atMs"])
        row._time.set_label(position)
        parts = self._preview_parts(moment)
        row._preview.set_label(" · ".join(parts))
        seek_name = text("moments.seek.a11y", position=position)
        row._seek.update_property([Gtk.AccessibleProperty.LABEL], [seek_name])
        row._seek.update_property([Gtk.AccessibleProperty.DESCRIPTION], [" · ".join(parts)])
        row._seek.set_tooltip_text(seek_name)
        row._remove.update_property([Gtk.AccessibleProperty.LABEL], [text("moments.remove") + ", " + position])
