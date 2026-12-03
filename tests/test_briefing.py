import datetime as dt
import json

import duckdb
import pytest

from conftest import utc
from ercot_signal import briefing, targets
from ercot_signal.config import PathSpec
from ercot_signal.timeutil import hour_map

PATH = PathSpec(source="HB_WEST", sink="HB_NORTH")


def write_hourly(cfg, days):
    """days: {date: (dart, rt_known_at)}; source RT = DA = 20, sink DA = 20 and RT = 20 + dart."""
    rows = []
    for d, (dart, rt_known) in days.items():
        da_known = dt.datetime.combine(d - dt.timedelta(days=1), dt.time(18), dt.UTC)
        for he, flag, h in hour_map(d):
            for loc, rt in (("HB_WEST", 20.0), ("HB_NORTH", 20.0 + dart)):
                rows.append((loc, d, he, flag, h, 20.0, 20.0, rt, rt, da_known, rt_known, 4))
    path = cfg.data_dir / targets.HOURLY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(
        """CREATE TABLE t (location VARCHAR, delivery_date DATE, he INT, dst_flag VARCHAR,
             hour_start TIMESTAMPTZ, da_first DOUBLE, da_final DOUBLE, rt_first DOUBLE, rt_final DOUBLE,
             da_known_at TIMESTAMPTZ, rt_known_at TIMESTAMPTZ, rt_intervals INT)"""
    )
    con.executemany("INSERT INTO t VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.execute(f"COPY t TO '{path}' (FORMAT parquet)")


def known(d):
    return dt.datetime.combine(d + dt.timedelta(days=1), dt.time(6), dt.UTC)


def test_ranges_use_only_known_history_outside_the_lockbox(cfg):
    dec25 = {dt.date(2025, 12, 5) + dt.timedelta(days=i): (float(i), None) for i in range(20)}
    days = {d: (v, known(d)) for d, (v, _) in dec25.items()}
    days |= {
        dt.date(2026, 11, 1) + dt.timedelta(days=i): (1000.0, known(dt.date(2026, 11, 1))) for i in range(24)
    }
    days[dt.date(2026, 11, 25)] = (5.0, known(dt.date(2026, 11, 25)))
    days[dt.date(2026, 12, 9)] = (500.0, known(dt.date(2026, 12, 9)))  # RT known after the decision
    write_hourly(cfg, days)

    dec = briefing.market_ranges(cfg, [PATH], dt.date(2026, 12, 10), utc(2026, 12, 9, 15, 40))
    h = dec[PATH.name][17]
    assert h["days"] == 20 and h["from"] == "month"  # Dec 2025 only: Dec 9 was not yet known
    assert h["median"] == pytest.approx(9.5)
    assert h["q"][cfg.benchmarks.quantiles.index(0.5)] == pytest.approx(0.0)  # centred: RT = DA

    nov = briefing.market_ranges(cfg, [PATH], dt.date(2026, 11, 27), utc(2026, 11, 26, 15, 40))
    assert nov[PATH.name] == {}  # the 1000s are lockbox days: never used

    rates = briefing.scarcity_rates(cfg, dt.date(2026, 12, 10), utc(2026, 12, 9, 15, 40))
    assert (
        rates["HB_NORTH RT-DA > $50"]["hourly_rate"] == 0.0 and rates["HB_NORTH RT-DA > $50"]["hours"] == 480
    )
    assert (
        briefing.scarcity_rates(cfg, dt.date(2026, 11, 27), utc(2026, 11, 26, 15, 40)) == {}
    )  # too few days


def test_build_writes_a_labelled_briefing_and_refuses_lockbox_days(cfg, tmp_path):
    write_hourly(
        cfg,
        {
            dt.date(2025, 12, 5) + dt.timedelta(days=i): (
                1.0,
                known(dt.date(2025, 12, 5) + dt.timedelta(days=i)),
            )
            for i in range(20)
        },
    )
    z = cfg.data_dir / "derived/resource_zones.json"
    z.write_text(json.dumps({"zones": {}, "nodes": {}}))
    with pytest.raises(ValueError, match="lockbox"):
        briefing.build(cfg, dt.date(2026, 11, 10), out_dir=tmp_path)
    out = briefing.build(cfg, dt.date(2026, 12, 10), now=utc(2026, 12, 9, 20), out_dir=tmp_path)
    md = out.read_text()
    assert "No DART forecast" in md and "Not trading advice" in md
    assert "Will these constraints bind" in md  # shown even when the model cannot run
    assert "As of Dec 09 09:40 CPT" in md  # capped at the decision time
    assert "### `HB_WEST->HB_NORTH`" in md and "Not enough history outside the lockbox" in md  # other paths
