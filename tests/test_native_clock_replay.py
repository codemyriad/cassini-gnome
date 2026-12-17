# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1581. All times are simulated input milliseconds."""

import pytest

pytest.importorskip("numpy")

import native_clock_replay as clock


def test_first_minute(tmp_path):
    result, trace = clock.replay(tmp_path, "clean")
    first = result["first_ms"]
    assert first["missing_frames"] == 0
    assert first["committed"] == first["fixed_clock"] == 1000
    assert first["early_gate"] == first["early_decode_start"] == 3000
    assert first["early_decode_end"] == first["early_result"] == 3040
    assert first["readable"] == first["gate_close"] == first["decode_start"] == 61000
    assert first["decode_end"] == first["callback"] == 61040
    polls = {e["ms"]: e for e in trace if e["stage"] == "poll"}
    assert polls[60000]["committed48"] == 60 * 48000
    assert polls[60000]["safe48"] == 0
    assert polls[61000]["safe48"] == 2880287
    for stage in ("early_gate", "gate_close"):
        phrase = next(e for e in trace if e["stage"] == stage)
        assert (phrase["start16"], phrase["end16"]) == (1024, 44544)
    assert result["pre_stop"] == 15
    assert result["extra"] == result["hash_mismatches"] == 16
    assert len([e for e in trace if e["stage"] == "callback"]) == result["final"] == 17


@pytest.mark.parametrize(
    ("case", "pre", "extra", "count"),
    [
        ("short", 0, 1, 2),
        ("jitter", 0, 2, 2),
        ("rotation", 2, 0, 2),
        ("mask", 0, 1, 1),
        ("stop", 0, 0, 1),
    ],
)
def test_sealed_parity(tmp_path, case, pre, extra, count):
    result, trace = clock.replay(tmp_path, case)
    assert result["pre_stop"] == pre
    assert result["extra"] == result["hash_mismatches"] == extra
    assert result["final"] == count
    if not pre:
        assert result["first_ms"]["gate_close"] == result["first_ms"]["stop"]
    if case == "stop":
        assert next(e["reason"] for e in trace if e["stage"] == "gate_close") == "flush"


def test_delay_controls(tmp_path):
    nominal, _ = clock.replay(tmp_path / "nominal", "nominal")
    busy, _ = clock.replay(tmp_path / "busy", "busy")
    quiet, _ = clock.replay(tmp_path / "quiet", "quiet")
    assert quiet["first_ms"]["quiet"] == 1000 and not quiet["final"]
    for result in (nominal, busy, quiet):
        assert not result["extra"] and "fixed_clock" not in result["first_ms"]
    assert nominal["first_ms"]["gate_close"] == busy["first_ms"]["gate_close"] == 3000
    assert nominal["first_ms"]["callback"] == 3040
    assert busy["first_ms"]["decoder_busy"] == 3000
    assert busy["first_ms"]["decode_start"] == 3250
    assert busy["first_ms"]["callback"] == 3290


@pytest.mark.parametrize("demand", [clock.Demand(interested=False), clock.Demand(spare=False)])
def test_no_speculative_io(tmp_path, demand, monkeypatch):
    monkeypatch.setattr(clock, "newest_phrase", lambda *_: pytest.fail("unexpected speculative read"))
    result, _ = clock.replay(tmp_path, "short", demand)
    assert not result["extra"] and result["final"] == 2


def test_generation_changes_during_read(tmp_path, monkeypatch):
    demand = clock.Demand()
    read = clock.newest_phrase

    def stale(*args):
        phrase = read(*args)
        if phrase:
            demand.generation += 1
        return phrase

    monkeypatch.setattr(clock, "newest_phrase", stale)
    result, _ = clock.replay(tmp_path, "short", demand)
    assert demand.generation == 1 and not result["extra"]


def test_fail_closed():
    row = dict(
        id="system",
        kind="system",
        file=clock.SOURCE,
        startOffsetMs=0,
        sampleRate=48000,
        channels=1,
        clockAnchors=[[0, 0]],
    )
    manifest = dict(state="recording", events=clock.OWNED, tracks=[row])
    demand = clock.Demand()
    assert clock.eligible(manifest, demand, 0)
    for change in (dict(gapFrames=1), dict(muted=True), dict(file="track-other.wav"), dict(startOffsetMs=None)):
        assert not clock.eligible(dict(manifest, tracks=[dict(row, **change)]), demand, 0)
    for events in (
        [],
        [dict(clock.OWNED[0], others=False), clock.OWNED[1]],
        [clock.OWNED[0], dict(clock.OWNED[1], source="browser")],
    ):
        assert not clock.eligible(dict(manifest, events=events), demand, 0)
