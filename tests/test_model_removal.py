# SPDX-License-Identifier: GPL-3.0-or-later
"""D117 (HARMONY §7 confirmation 6): Remove… is low-prominence and always two steps.

The GTK flow against real model files runs in tests/ui/{speech,diarization,voice}-models.py
(helpers in tests/ui/model_removal_ui.py).
"""

from functools import partial
from types import SimpleNamespace

import pytest

from cassini_talk.strings import text


def settings_dialog():
    try:
        from cassini_talk import settings_dialog
    except (ImportError, ValueError) as error:
        pytest.skip(f"Settings dialog is unavailable: {error}")
    return settings_dialog


class Speech:
    def __init__(self, **state):
        self.state = dict(downloaded=True, downloading=False, busy=False, selected="parakeet", **state)
        self.removed = 0

    def snapshot(self):
        return dict(self.state)

    def remove(self):
        self.removed += 1
        self.state.update(downloaded=False, selected="whistle", notice="models.parakeetUltra.removedFallback")
        return True


def speech_dialog(module, models):
    asked, rendered = [], []
    dialog = SimpleNamespace(
        app=SimpleNamespace(speech_models=models),
        render_models=lambda: rendered.append(True),
        _ask_remove=lambda name, installed, remove: asked.append((name, installed, remove)),
    )
    dialog._ask_remove_speech = partial(module.SettingsDialog._ask_remove_speech, dialog)
    return dialog, asked, rendered


def test_first_click_on_remove_only_asks_and_the_second_step_removes_with_fallback():
    module = settings_dialog()
    from cassini_talk.parakeet_model import INSTALLED_BYTES

    models = Speech()
    dialog, asked, rendered = speech_dialog(module, models)
    module.SettingsDialog._model_action(dialog)
    assert models.removed == 0 and models.state["downloaded"]  # Step 1 deletes nothing.
    assert [(name, size) for name, size, _ in asked] == [(text("models.parakeetUltra.name"), INSTALLED_BYTES)]
    asked[0][2]()  # Step 2: the destructive primary.
    assert models.removed == 1 and models.state["selected"] == "whistle"
    assert models.state["notice"] == "models.parakeetUltra.removedFallback"
    assert rendered


@pytest.mark.parametrize("state", [dict(downloaded=False), dict(busy=True), dict(downloading=True, busy=True)], ids=str)
def test_a_late_confirmation_never_removes_a_model_that_is_no_longer_idle_on_disk(state):
    module = settings_dialog()
    models = Speech()
    dialog, asked, _ = speech_dialog(module, models)
    module.SettingsDialog._model_action(dialog)
    models.state.update(state)
    asked[0][2]()
    assert models.removed == 0


def test_remove_trigger_is_flat_and_dim_never_suggested_or_destructive():
    module = settings_dialog()

    class Button:
        def __init__(self):
            self.classes = set()

        def add_css_class(self, name):
            self.classes.add(name)

        def remove_css_class(self, name):
            self.classes.discard(name)

    button = Button()
    module.remove_style(button, True)
    assert button.classes == {"flat", "dim-label"}
    module.remove_style(button, False)  # The same button turns back into Download.
    assert button.classes == set()


def test_confirmation_six_copy_comes_from_the_shared_catalog():
    from cassini_talk.parakeet_model import INSTALLED_BYTES
    from cassini_talk.ux_formats import size

    assert text("models.remove") == "Remove…"
    assert text("confirm.removeModel.title", model="Parakeet Ultra") == "Remove Parakeet Ultra?"
    assert text("confirm.removeModel.body", size=size(INSTALLED_BYTES)) == (
        f"Its files ({size(INSTALLED_BYTES)}) are deleted. You can download it again later."
    )
    assert text("confirm.removeModel.primary") == "Remove"


def test_every_remove_path_goes_through_confirmation_six():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "src/cassini_talk/settings_dialog.py").read_text()
    # Only the confirmed callbacks call remove(); the action handlers ask first.
    assert source.count("._remove_optional(") == 2
    assert source.count("speech_models.remove()") == 1
    for handler in ("_model_action", "_nemotron_action", "_voice_action"):
        body = source.split(f"def {handler}(")[1].split("\n    def ")[0]
        assert "_ask_remove_" in body and ".remove()" not in body and "_remove_optional" not in body, handler
