# SPDX-License-Identifier: GPL-3.0-or-later
"""D117 helpers for tests/ui model scripts: Remove… opens confirmation 6 and deletes only on Remove."""

from gi.repository import Adw, Gtk


def _buttons(widget):
    stack = [widget]
    while stack:
        current = stack.pop()
        if isinstance(current, Gtk.Button):
            yield current
        child = current.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()


def assert_low_prominence(button):
    assert button.get_label() == "Remove…", button.get_label()
    assert button.has_css_class("flat") and button.has_css_class("dim-label"), button.get_css_classes()
    assert not button.has_css_class("suggested-action") and not button.has_css_class("destructive-action")


def answer(dialog, until, files, name, *, cancel_with):
    """The first click opened confirmation 6 and left `files` on disk; answer it with `cancel_with`.

    cancel_with is "Cancel" (the button), "close" (Esc: the close response) or "Remove".
    """
    alert = dialog.removal
    assert isinstance(alert, Adw.AlertDialog), "Remove… did not open confirmation 6"
    until(lambda: alert.get_mapped() and alert.get_width() > 0, "confirmation 6 did not appear")
    assert files.exists(), "the first click on Remove… deleted model files"
    assert alert.get_heading() == f"Remove {name}?", alert.get_heading()
    assert alert.get_body().startswith("Its files (") and "download it again later" in alert.get_body()
    assert alert.get_default_response() == "cancel" and alert.get_close_response() == "cancel"
    assert alert.get_response_label("delete") == "Remove"
    assert alert.get_response_appearance("delete") == Adw.ResponseAppearance.DESTRUCTIVE
    if cancel_with == "close":
        alert.close()
    else:
        button = next(b for b in _buttons(alert) if b.get_label() == cancel_with)
        until(lambda: button.get_mapped() and button.get_width() > 0)
        assert button.activate()
    until(lambda: dialog.removal is None, "confirmation 6 did not close")
    if cancel_with != "Remove":
        assert files.exists(), f"{cancel_with} on confirmation 6 deleted model files"
