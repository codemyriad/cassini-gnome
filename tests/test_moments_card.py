# SPDX-License-Identifier: GPL-3.0-or-later
"""D116 (D-1292): the marked-moments card's list model is lazy and changes by one splice (BUG-CLASSES #1/#2).

Widget building and the preview index are covered with a real ListView in tests/ui/moments.py.
"""

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
from zirmeto import moments_card  # noqa: E402
from zirmeto.moments_card import MomentsModel, changed_span  # noqa: E402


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


@pytest.mark.parametrize("count", [10_000, 20_000])
def test_replacing_scales_linearly_with_the_moment_count(monkeypatch, count):
    """BUG-CLASSES #1/#17: bound both key construction and the splice search by input size."""
    moment_key = moments_card.moment_key
    builds = comparisons = 0

    class CountedKey:
        def __init__(self, moment):
            nonlocal builds
            builds += 1
            self.key = moment_key(moment)

        def __eq__(self, other):
            nonlocal comparisons
            comparisons += 1
            return self.key == other.key

    monkeypatch.setattr(moments_card, "moment_key", CountedKey)
    items = moments_of(count)
    model = MomentsModel()
    model.replace(items)
    for _ in range(20):
        middle = len(items) // 2
        items = items[:middle] + items[middle + 1 :]
        builds = comparisons = 0
        assert model.replace(items) == (middle, 1, 0)
        # One key per remaining moment. The prefix and suffix cover the new
        # list once, plus one failed comparison at the deletion.
        assert 0 < builds <= len(items)
        assert 0 < comparisons <= len(items) + 1
