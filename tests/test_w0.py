import datetime as dt
import math

import duckdb
import pytest

from ercot_signal import final, w0
from ercot_signal.timeutil import decision_time, hours_of_day

REGIONS = w0.SYSTEM_REGIONS["wind"]
REG = {
    "features": {
        "gap": {"wind": {"central": "STWPF", "cautious": "WGRPP", "regions": ["SYSTEM_WIDE", "WEST"]}},
        "recent_error": {
            "days": 7,
            "wind": {"forecast": "STWPF", "regions": ["system", "WEST"]},
            "stats": [],
        },
    }
}


def write_vintage(cfg, rows):
    """rows: (series, location, valid_start, published_at, value) for wind_region."""
    d = cfg.data_dir / "vintage/source=wind_region/month=2026-01"
    d.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE t (series VARCHAR, location VARCHAR, valid_start TIMESTAMPTZ, published_at TIMESTAMPTZ,"
        " version BIGINT, value DOUBLE)"
    )
    con.executemany("INSERT INTO t VALUES (?,?,?,?,1,?)", rows)
    con.execute(f"COPY t TO '{d}/x.parquet' (FORMAT parquet)")


def test_gap_and_recent_error_are_point_in_time(cfg):
    d1, d2 = dt.date(2026, 1, 9), dt.date(2026, 1, 11)  # D-2: its actuals are public by the decision
    t1, t2 = (decision_time(d, cfg.decision.time, cfg.decision.lead_days) for d in (d1, d2))
    rows = []
    for h in hours_of_day(d1):
        for r in REGIONS:
            rows.append(("STWPF", r, h, t1 - dt.timedelta(hours=2), 100.0))  # stood at d1's decision
            rows.append(("STWPF", r, h, t1 + dt.timedelta(hours=5), 500.0))  # later revision: not used
            rows.append(("GEN", r, h, h + dt.timedelta(hours=4), 90.0))  # published before t2
    for h in hours_of_day(d2):
        for r in [*REGIONS, "SYSTEM_WIDE"]:
            rows.append(("STWPF", r, h, t2 - dt.timedelta(hours=1), 300.0))
            rows.append(("WGRPP", r, h, t2 - dt.timedelta(hours=1), 250.0))
            rows.append(("WGRPP", r, h, t2, 0.0))  # published at t2: invisible
    write_vintage(cfg, rows)
    stood: dict = {}
    w0.day_features(cfg, REG, d1, stood)
    out = w0.day_features(cfg, REG, d2, stood)
    r = out[12]
    assert r["w0_wind_gap_SYSTEM_WIDE"] == 50.0 and r["w0_wind_gap_WEST_day"] == 50.0
    assert r["w0_wind_bias7_WEST"] == pytest.approx(-10.0)  # 90 - 100, not 90 - 500
    assert r["w0_wind_mae7_system"] == pytest.approx(10.0 * len(REGIONS))  # system = sum of regions
    assert len(out) == len(hours_of_day(d2))


def test_recent_error_is_missing_without_published_actuals(cfg):
    d = dt.date(2026, 1, 11)
    t = decision_time(d, cfg.decision.time, cfg.decision.lead_days)
    write_vintage(cfg, [("STWPF", "WEST", h, t - dt.timedelta(hours=1), 1.0) for h in hours_of_day(d)])
    r = w0.day_features(cfg, REG, d, {})[0]
    assert math.isnan(r["w0_wind_mae7_WEST"]) and math.isnan(r["w0_wind_gap_WEST"])  # no P80 either


def test_registration_windows_and_stamp(cfg):
    reg, h = w0.load_registration()
    assert reg["variants"] == ["fundamentals", "plus_w0", "placebo_w0"] and len(h) == 16
    assert "w0.py" not in {p.name for p in final.model_modules()}
    with pytest.raises(ValueError, match="protected"):
        w0.build(cfg, reg, dt.date(2026, 8, 1), dt.date(2026, 9, 2))


def test_clean_lists_then_deletes_only_registered_files(cfg):
    reg, _ = w0.load_registration()
    made = [cfg.data_dir / f for f in reg["cleanup"]["files"]]
    keep = cfg.data_dir / "derived/features.jsonl"
    for f in [*made, keep]:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
    assert sorted(w0.clean(cfg, yes=False)) == sorted(made) and all(f.exists() for f in made)
    w0.clean(cfg, yes=True)
    assert not any(f.exists() for f in made) and keep.exists()
