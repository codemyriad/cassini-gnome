# SPDX-License-Identifier: GPL-3.0-or-later
"""D116 (D-1292): the marked-moments card's list model is lazy and changes by one splice (BUG-CLASSES #1/#2).

Widget building and the preview index are covered with a real ListView in tests/ui/moments.py.
"""

import gc
import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
from cassini_talk.moments_card import MomentsModel, changed_span  # noqa: E402


@pytest.mark.parametrize(
    ("old", "new", "span"),
    [
        ([], [], (0, 0, 0)),
        ([], [1, 2], (0, 0, 2)),
        ([1, 2, 3], [1, 2, 3], (3, 0, 0)),
        ([1, 2, 3], [1, 3], (1, 1, 0)),
        ([1, 2, 3], [1, 2, 3, 4], (3, 0, 1)),
        ([1, 2, 3], [0, 1, 2, 3], (0, 0, 1)),
        ([1, 2, 3], [1, 9, 3], (1, 1, 1)),
        ([1, 1, 1], [1, 1], (2, 1, 0)),
        ([1, 2], [], (0, 2, 0)),
    ],
)
def test_changed_span_is_the_one_splice_between_two_lists(old, new, span):
    position, removed, added = changed_span(old, new)
    assert (position, removed, added) == span
    assert old[:position] + new[position : position + added] + old[position + removed :] == new


def moments_of(count, step=3_000):
    return [{"id": f"m{i}", "atMs": i * step} for i in range(count)]


def recorded(model):
    changes = []
    model.connect("items-changed", lambda _m, *span: changes.append(span))
    return changes


def test_the_model_makes_no_items_until_a_row_asks():
    model = MomentsModel()
    changes = recorded(model)
    made = []
    original = MomentsModel.do_get_item
    MomentsModel.do_get_item = lambda self, position: (made.append(position), original(self, position))[1]
    try:
        model.replace(moments_of(10_000))
    finally:
        MomentsModel.do_get_item = original
    assert changes == [(0, 0, 10_000)] and made == []
    assert model.get_n_items() == 10_000
    assert model.get_item(3).moment == {"id": "m3", "atMs": 9_000}
    assert model.get_item(10_000) is None


def test_removing_or_adding_one_moment_changes_one_position():
    model = MomentsModel()
    items = moments_of(10_000)
    model.replace(items)
    changes = recorded(model)
    model.replace(items[:5_000] + items[5_001:])
    model.replace(items[:5_000] + [{"id": "new", "atMs": 15_000_001}] + items[5_001:])
    model.replace(list(items[:5_000] + [{"id": "new", "atMs": 15_000_001}] + items[5_001:]))
    assert changes == [(5_000, 1, 0), (5_000, 0, 1)], "an unchanged list must not announce anything"


def test_replacing_scales_linearly_with_the_moment_count():
    """BUG-CLASSES #1/#17: thread CPU time, 2N against N, never wall clock.

    The cyclic GC is paused while measuring: each replace allocates a key per moment, and a
    gen-2 collection walks the whole test process's heap, a cost unrelated to N that would land
    in one run but not the other. Best of three absorbs scheduler and cache noise.
    """

    def once(count):
        items = moments_of(count)
        model = MomentsModel()
        model.replace(items)
        gc.collect()
        was_enabled = gc.isenabled()
        gc.disable()
        try:
            started = time.thread_time()
            for removed in range(1, 21):
                model.replace(items[:-removed])
            return time.thread_time() - started
        finally:
            if was_enabled:
                gc.enable()

    def cost(count):
        return min(once(count) for _ in range(3))

    small, large = cost(10_000), cost(20_000)
    assert large < 0.5, f"20 removals over 20k moments took {large:.3f}s of CPU"
    assert large < 3 * small + 0.02, f"not linear: {small:.3f}s → {large:.3f}s"
