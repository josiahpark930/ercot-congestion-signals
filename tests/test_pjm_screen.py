import datetime as dt
import json
import math

import pytest

from ercot_signal import pjm
from ercot_signal import pjm_screen as ps

E = ps.EPT


def iso(d, h=0, m=0):
    return f"{d:%Y-%m-%d}T{h:02d}:{m:02d}:00"


def store(cfg, key, rows, a=dt.date(2022, 1, 1), b=dt.date(2022, 3, 31)):
    f = pjm.FEEDS[key]
    pjm.save_month(pjm.month_file(cfg, key, a, b), [{k: r.get(k) for k in f.fields} for r in rows], f.fields)


def binding(c, d, h, v):
    return {
        "datetime_beginning_utc": iso(d, h),  # not used: days and hours come from the EPT column
        "datetime_beginning_ept": iso(d, h),
        "monitored_facility": c,
        "contingency_facility": "K",
        "shadow_price": str(v),
    }


def test_nerc_holidays_and_posting_rules():
    h22 = ps.nerc_holidays(2022)
    assert dt.date(2022, 12, 26) in h22 and dt.date(2022, 12, 25) not in h22  # Sunday -> Monday
    assert dt.date(2022, 1, 1) in h22  # Saturday: not moved
    assert {dt.date(2022, 5, 30), dt.date(2022, 9, 5), dt.date(2022, 11, 24)} <= h22
    assert ps.rt_known_at(dt.date(2023, 11, 22)) == dt.datetime(2023, 11, 24, 12, tzinfo=E)  # Thanksgiving
    assert ps.rt_known_at(dt.date(2022, 3, 4)) == dt.datetime(2022, 3, 7, 12, tzinfo=E)  # Friday
    assert ps.decision(dt.date(2022, 3, 8)) == dt.datetime(2022, 3, 7, 9, 30, tzinfo=E)
    assert ps.da_known_at(dt.date(2022, 3, 7)) < ps.decision(dt.date(2022, 3, 8))


def test_newest_known_day_is_three_or_more_days_back():
    days = {dt.date(2022, 2, 1) + dt.timedelta(days=i) for i in range(40)}
    assert ps.known_days(days, dt.date(2022, 3, 10))[0] == dt.date(2022, 3, 7)  # Thu: Mon is known
    assert ps.known_days(days, dt.date(2022, 3, 8))[0] == dt.date(2022, 3, 3)  # Tue: Fri posts Mon noon
    assert dt.date(2022, 2, 20) not in ps.known_days(days - {dt.date(2022, 2, 20)}, dt.date(2022, 3, 8))


def test_features_from_stored_files(cfg):
    days = [dt.date(2022, 2, 1) + dt.timedelta(days=i) for i in range(37)]  # Feb 1 - Mar 9
    rt = [binding("OTHER", d, 12, 0) for d in days]  # makes every day a data day
    rt += [binding("C1", dt.date(2022, 3, 1), 5, -4.0)]
    rt += [binding("C1", dt.date(2022, 3, 3), h, -12.5) for h in (5, 6)]
    rt += [binding("C1", dt.date(2022, 3, 7), 5, -99.0)]  # Monday: posts Tue noon, after the decision
    store(cfg, "rt", rt)
    store(
        cfg, "da", [binding("OTHER", dt.date(2022, 3, 7), 1, 0), binding("C1", dt.date(2022, 3, 7), 3, 3.0)]
    )
    last = dt.date(2022, 3, 31)
    r = ps.day_rows(
        ["C1"], dt.date(2022, 3, 8), ps.read_binding(cfg, "rt", last), ps.read_binding(cfg, "da", last), {}
    )[0]
    assert r["lag_last_known"] == 5.0 and r["bound_last_known"] == 1.0 and r["hours_last_known"] == 2.0
    assert r["rate_7d"] == pytest.approx(2 / 7) and r["days_since_bound"] == 5.0
    assert r["max_abs_shadow_7d"] == 12.5  # Monday's -99 is not known yet
    assert r["da_hours_bound_d1"] == 1.0 and r["da_max_abs_shadow_d1"] == 3.0


def test_load_uses_the_latest_known_snapshot_and_needs_all_west_zones(cfg):
    reg, _ = ps.load_registration()
    d = dt.date(2022, 3, 8)
    rows = []

    def snap(area, evaluated, mw):
        for h in range(24):
            rows.append(
                {
                    "evaluated_at_utc": evaluated,
                    "forecast_hour_beginning_utc": iso(d, h),
                    "forecast_hour_beginning_ept": iso(d, h),
                    "forecast_area": area,
                    "forecast_load_mw": str(mw),
                }
            )

    snap("RTO", iso(dt.date(2022, 3, 7), 8), 100)  # known 08:30 UTC
    snap("RTO", iso(dt.date(2022, 3, 7), 14, 10), 999)  # known 14:40 UTC; decision is 14:30 UTC
    for z in reg["features"]["load"]["west"]:
        snap(z, iso(dt.date(2022, 3, 7), 8), 10)
    for z in reg["features"]["load"]["west"][:-1]:  # a later snapshot missing one zone
        snap(z, iso(dt.date(2022, 3, 7), 9), 50)
    store(cfg, "load", rows)
    f = ps.load_features(ps.read_load(cfg, reg), reg["features"]["load"]["areas"], d)
    assert f["load_rto_mean"] == 100.0 and f["load_west_mean"] == 60.0 and f["load_west_max"] == 60.0
    assert math.isnan(f["load_midatl_mean"])


def test_folds_train_only_on_outcomes_posted_by_the_first_decision():
    rows = [{"delivery_date": dt.date(2022, 12, 28) + dt.timedelta(days=i)} for i in range(4)]
    got = [r["delivery_date"] for r in ps.train_rows(rows, dt.date(2023, 1, 1))]
    assert got == [dt.date(2022, 12, 28), dt.date(2022, 12, 29)]  # Fri 30th posts Tue Jan 3
    reg, _ = ps.load_registration()
    m = ps.fold_months(reg)
    assert m[0] == dt.date(2023, 1, 1) and m[-1] == dt.date(2024, 12, 1) and len(m) == 24


def test_universe_ranks_by_binding_days_in_the_selection_year():
    reg, _ = ps.load_registration()
    bound = {("B", dt.date(2022, 1, 1)): (1, 1.0), ("B", dt.date(2022, 1, 2)): (1, 1.0)}
    bound |= {("A", dt.date(2022, 1, 1)): (1, 1.0), ("Z", dt.date(2023, 1, 1)): (1, 1.0)}
    assert ps.universe(reg, {"bound": bound, "days": set()}) == ["B", "A"]


def test_screen_needs_every_file_and_runs_once(cfg):
    with pytest.raises(pjm.NotAllowed, match="missing"):
        ps.run_screen(cfg)
    p = cfg.data_dir / pjm.SCORES
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"gate": {"pass": False}}))
    with pytest.raises(pjm.NotAllowed, match="runs once"):
        ps.run_screen(cfg)


def synthetic_market(cfg, monkeypatch, tmp_path, end=dt.date(2023, 2, 28)):
    """A small market Nov 2022 - `end`; the registration shrunk to fit it."""
    import random

    reg, h = ps.load_registration()
    reg = {**reg, "fetch": {"start": dt.date(2022, 11, 1), "end": dt.date(2023, 2, 28)}}
    reg["universe"] = {
        "select_window": {"start": dt.date(2022, 11, 1), "end": dt.date(2022, 12, 31)},
        "top_n": 4,
    }
    reg["screen"] = {**reg["screen"], "rows": {"start": dt.date(2022, 12, 1), "end": dt.date(2023, 2, 28)}}
    reg["confirm"] = {
        **reg["confirm"],
        "window": {"start": dt.date(2023, 3, 1), "end": dt.date(2023, 4, 30)},
        "fetch": {"start": dt.date(2023, 2, 1), "end": dt.date(2023, 4, 30)},
        "train": {"start": dt.date(2022, 12, 1), "end": dt.date(2023, 2, 28)},
    }
    monkeypatch.setattr(ps, "load_registration", lambda: (reg, h))
    monkeypatch.setattr(ps, "REPORT", tmp_path / "side_pjm.md")
    monkeypatch.setattr(ps, "CONFIRM_REPORT", tmp_path / "side_pjm_confirm.md")
    rng = random.Random(1)
    state = {c: False for c in "ABCDE"}
    by_month: dict = {}
    d = reg["fetch"]["start"]
    while d <= end:
        rows = [binding("OTHER", d, 12, 0)]
        for i, c in enumerate("ABCDE"):
            state[c] = rng.random() < (0.9 if state[c] else 0.1 + 0.05 * i)  # persistent spells
            if state[c]:
                rows.append(binding(c, d, 10, -5.0))
        by_month.setdefault((d.year, d.month), []).extend(rows)
        d += dt.timedelta(days=1)
    for a, b in pjm.months(reg["fetch"]["start"], end):
        rows = by_month[(a.year, a.month)]
        store(cfg, "rt", rows, a, b)
        store(cfg, "da", rows, a, b)
        store(cfg, "load", [], a, b)
    return reg


def test_end_to_end_on_a_small_synthetic_market(cfg, monkeypatch, tmp_path):
    synthetic_market(cfg, monkeypatch, tmp_path)
    s = ps.run_screen(cfg)
    assert len(s["universe"]) == 4 and "OTHER" not in s["universe"]
    assert s["days"] == 59 and s["rows"] == 4 * 59 and s["rows_built"] == 4 * 90
    assert s["rt_gap_days"] == [] and s["da_missing_days"] == 0
    assert set(s["gate"]) >= {"pass", "skill", "ci"}
    md = (tmp_path / "side_pjm.md").read_text()
    assert "Gate" in md and not any(f"`{c}`" in md for c in "ABCDE")  # no constraint names in the report
    assert (cfg.data_dir / pjm.SCORES).exists()


def test_confirmation_needs_a_pass_and_every_file_then_runs_once(cfg, monkeypatch, tmp_path):
    synthetic_market(cfg, monkeypatch, tmp_path, end=dt.date(2023, 2, 28))
    with pytest.raises(pjm.NotAllowed, match="after the screen passed"):
        ps.run_confirm(cfg)
    screen = ps.run_screen(cfg)
    p = cfg.data_dir / pjm.SCORES
    p.write_text(json.dumps({**screen, "gate": {**screen["gate"], "pass": True}}, default=str))
    with pytest.raises(pjm.NotAllowed, match="pjm-fetch --confirm"):
        ps.run_confirm(cfg)  # March and April are not stored


def test_confirmation_trains_once_on_the_screen_universe(cfg, monkeypatch, tmp_path):
    synthetic_market(cfg, monkeypatch, tmp_path, end=dt.date(2023, 4, 30))
    screen = ps.run_screen(cfg)  # reads nothing after the screen window
    (cfg.data_dir / pjm.SCORES).write_text(
        json.dumps({**screen, "gate": {**screen["gate"], "pass": True}}, default=str)
    )
    calls = []
    real = ps.constraints.fit_once
    monkeypatch.setattr(ps.constraints, "fit_once", lambda *a: calls.append(a) or real(*a))
    s = ps.run_confirm(cfg)
    assert len(calls) == 1  # no retraining
    _, train, test = calls[0]
    assert max(r["delivery_date"] for r in train) == dt.date(2023, 2, 26)  # Mon 27th posts Tue 28th noon
    assert min(r["delivery_date"] for r in test) == dt.date(2023, 3, 1) and s["days"] == 61
    assert s["universe"] == screen["universe"] and s["rows"] == 4 * 61
    md = (tmp_path / "side_pjm_confirm.md").read_text()
    assert "Confirmation" in md and not any(f"`{c}`" in md for c in "ABCDE")
    with pytest.raises(pjm.NotAllowed, match="runs once"):
        ps.run_confirm(cfg)
