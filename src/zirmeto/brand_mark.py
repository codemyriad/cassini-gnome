# SPDX-License-Identifier: GPL-3.0-or-later
"""Pinecone brand mark and lowercase zirmeto.talk wordmark lockup (L-04, L-15)."""

from __future__ import annotations

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk  # noqa: E402

ICON_RESOURCE_PREFIX = "/io/codemyriad/Zirmeto/icons"
ABOUT_MARK_ICON_NAME = "pinecone-symbolic"

WORDMARK_TEXT = "zirmeto.talk"
WORDMARK_FONT_PX = 18
WORDMARK_FONT_WEIGHT = 500
NAV_MARK_HEIGHT_PX = 26
HERO_MARK_HEIGHT_PX = 40


def ensure_about_mark_icon(display: Gdk.Display | None = None) -> str:
    """Register the shared symbolic Pinecone for the hero and About dialog."""
    target = display if display is not None else Gdk.Display.get_default()
    if target is not None:
        theme = Gtk.IconTheme.get_for_display(target)
        if ICON_RESOURCE_PREFIX not in (theme.get_resource_path() or []):
            theme.add_resource_path(ICON_RESOURCE_PREFIX)
    return ABOUT_MARK_ICON_NAME


class BrandMark(Gtk.Image):
    """The square symbolic icon inherits the theme's ink colour."""

    def __init__(self, height_px: int = NAV_MARK_HEIGHT_PX):
        super().__init__(
            icon_name=ensure_about_mark_icon(),
            pixel_size=max(12, int(height_px)),
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            can_target=False,
        )
        self.update_property([Gtk.AccessibleProperty.LABEL], ["Zirmeto"])


class BrandLockup(Gtk.Box):
    """In-app Pinecone mark paired with lowercase medium-weight zirmeto.talk wordmark (L-15)."""

    def __init__(self, mark_height_px: int = NAV_MARK_HEIGHT_PX, *, spacing: int = 8):
        super().__init__(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=spacing,
            valign=Gtk.Align.CENTER,
        )
        self.add_css_class("brand-lockup")
        self.mark = BrandMark(mark_height_px)
        self.mark.set_accessible_role(Gtk.AccessibleRole.PRESENTATION)
        self.wordmark = Gtk.Label(label=WORDMARK_TEXT, valign=Gtk.Align.CENTER)
        self.wordmark.add_css_class("brand-wordmark")
        self.append(self.mark)
        self.append(self.wordmark)
