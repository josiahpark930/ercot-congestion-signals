import datetime as dt
import random

import pytest

from ercot_signal import events, final

REG = {
    "paths": ["A->B"],
    "events": {
        "big": {"features": ["x"], "rule": "top_decile"},
        "any": {"features": ["n", "m"], "rule": "at_least_one"},
    },
    "outcomes": ["mean_dart"],
    "min_event_days": 10,
    "bootstrap": {"reps": 400, "block_days": 7, "seed": 11},
    "screen": {"alpha": 0.05},
}
DAYS = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(180)]


def test_flags_top_decile_at_least_one_and_missing_inputs():
    rows = {("A->B", d): {"x": float(i), "n": float(i % 7 == 0), "m": 0.0} for i, d in enumerate(DAYS)}
    rows[("A->B", DAYS[5])]["m"] = float("nan")  # input missing that day
    f = events.event_flags(rows, REG, DAYS)
    assert sum(bool(v) for v in f["big"]["A->B"].values()) == 18  # top 10% of 180 days
    assert f["big"]["A->B"][DAYS[-1]] and not f["big"]["A->B"][DAYS[0]]
    assert f["any"]["A->B"][DAYS[7]] and not f["any"]["A->B"][DAYS[1]]
    assert f["any"]["A->B"][DAYS[5]] is None


def test_effect_is_month_stratified():
    days = [dt.date(2026, 1, 1), dt.date(2026, 1, 2), dt.date(2026, 2, 1), dt.date(2026, 2, 2)]
    # February is 100 higher on every day: a seasonal level, not an event effect
    assert events.stratified_effect(days, [True, False, True, False], [5.0, 0.0, 105.0, 100.0]) == 5.0


def test_screen_finds_a_planted_effect_and_not_noise():
    rng = random.Random(0)
    flags = {
        "big": {"A->B": {d: i % 9 == 0 for i, d in enumerate(DAYS)}},
        "any": {"A->B": {d: i % 11 == 0 for i, d in enumerate(DAYS)}},
    }
    out = {
        "A->B": {d: {"mean_dart": rng.gauss(0, 1) + (8.0 if i % 9 == 0 else 0.0)} for i, d in enumerate(DAYS)}
    }
    res = {r["event"]: r for r in events.screen(REG, flags, out)}
    assert res["big"]["passes"] and res["big"]["effect"] == pytest.approx(8, abs=1)
    assert not res["any"]["passes"]
    assert res["big"]["adj_level"] == pytest.approx(1 - 0.05 / 2)


def test_too_few_events_are_not_tested():
    flags = {
        "big": {"A->B": {d: i < 3 for i, d in enumerate(DAYS)}},
        "any": {"A->B": {d: False for d in DAYS}},
    }
    out = {"A->B": {d: {"mean_dart": 0.0} for d in DAYS}}
    assert {r["status"] for r in events.screen(REG, flags, out)} == {"too few events"}


def test_windows_never_touch_the_lockbox_or_the_final_test(cfg):
    events.check_window(cfg, dt.date(2025, 12, 7), dt.date(2026, 8, 31))
    events.check_window(cfg, dt.date(2027, 3, 1), dt.date(2027, 5, 31))
    for a, b in [(dt.date(2026, 8, 1), dt.date(2026, 9, 1)), (dt.date(2027, 2, 1), dt.date(2027, 3, 31))]:
        with pytest.raises(ValueError, match="protected"):
            events.check_window(cfg, a, b)


def test_registration_loads_and_is_outside_the_final_test_stamp(cfg):
    reg, h = events.load_registration()
    assert len(reg["events"]) * len(reg["paths"]) * len(reg["outcomes"]) == 48 and len(h) == 16
    events.check_window(cfg, reg["screen"]["window"]["start"], reg["screen"]["window"]["end"])
    events.check_window(cfg, reg["confirm"]["window"]["start"], reg["confirm"]["window"]["end"])
    assert "events.py" not in {p.name for p in final.model_modules()}
