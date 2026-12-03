import datetime as dt
import json
import math

import duckdb
import pytest

from conftest import utc
from ercot_signal import benchmarks, metrics, selection, targets, trials
from ercot_signal.config import DateSpan, PathSpec
from ercot_signal.normalise import connect
from ercot_signal.timeutil import decision_time, he_to_utc

COLS = [
    "series",
    "location",
    "valid_start",
    "valid_end",
    "value",
    "published_at",
    "posted_at",
    "version",
    "fetched_at",
]


def write_vintage(data_dir, source, rows):
    """rows: (series, location, valid_start, minutes, value, published_at, version)."""
    path = data_dir / "vintage" / f"source={source}" / "month=2026-01" / "part-test.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    con.execute(
        "CREATE TABLE t (series VARCHAR, location VARCHAR, valid_start TIMESTAMPTZ, valid_end TIMESTAMPTZ,"
        " value DOUBLE, published_at TIMESTAMPTZ, posted_at TIMESTAMPTZ, version BIGINT,"
        " fetched_at TIMESTAMPTZ)"
    )
    if rows:
        con.executemany(
            "INSERT INTO t VALUES (?,?,?,?,?,?,?,?,?)",
            [
                (s, loc, v, v + dt.timedelta(minutes=m), val, p, p, ver, p)
                for s, loc, v, m, val, p, ver in rows
            ],
        )
    con.execute(f"COPY t TO '{path}' (FORMAT parquet)")


# ---------------------------------------------------------------- metrics


def test_pinball_and_skill():
    assert metrics.pinball(10, 8, 0.9) == pytest.approx(1.8)
    assert metrics.pinball(10, 12, 0.9) == pytest.approx(0.2)
    assert metrics.mean_pinball([1.0], [[0.0, 0.0]], [0.1, 0.9]) == pytest.approx(0.5)
    assert metrics.skill(1.0, 2.0) == 0.5
    assert math.isnan(metrics.skill(1.0, 0.0))


def test_coverage_brier_ap_pearson():
    assert metrics.coverage([1, 5, 9], [0, 0, 0], [5, 5, 5]) == pytest.approx(2 / 3)
    assert metrics.brier([1, 0], [0.5, 0.5]) == 0.25
    # ranking: 0.9 (pos), 0.8 (neg), 0.7 (pos) -> AP = 0.5*1 + 0.5*(2/3)
    assert metrics.average_precision([1, 0, 1], [0.9, 0.8, 0.7]) == pytest.approx(0.5 + 1 / 3)
    assert metrics.average_precision([1, 0], [0.5, 0.5]) == pytest.approx(0.5)  # ties grouped
    assert math.isnan(metrics.average_precision([0, 0], [0.1, 0.2]))
    assert metrics.pearson([1, 2, 3], [2, 4, 6]) == pytest.approx(1.0)
    assert math.isnan(metrics.pearson([1, 1], [1, 2]))


# ---------------------------------------------------------------- hourly prices and targets

DAY = dt.date(2026, 1, 10)
H = he_to_utc(DAY, 15)  # HE15
PUB_DA = utc(2026, 1, 9, 19, 30)


def _rt(loc, values, pubs, version=1):
    return [
        ("spp", loc, H + dt.timedelta(minutes=15 * i), 15, v, p, version)
        for i, (v, p) in enumerate(zip(values, pubs, strict=True))
    ]


@pytest.fixture
def store(tmp_path):
    pubs = [H + dt.timedelta(minutes=15 * (i + 1), seconds=60) for i in range(4)]
    rt = (
        _rt("HB_WEST", [10, 20, 30, 40], pubs)
        + _rt("HB_NORTH", [50, 50, 50, 50], pubs)
        # a later correction of one HB_WEST interval
        + [("spp", "HB_WEST", H, 15, 90.0, utc(2026, 1, 20), 2)]
    )
    write_vintage(tmp_path, "rt_spp", rt)
    write_vintage(
        tmp_path,
        "dam_spp",
        [("spp", "HB_WEST", H, 60, 30.0, PUB_DA, 1), ("spp", "HB_NORTH", H, 60, 45.0, PUB_DA, 1)],
    )
    targets.build_hourly(tmp_path, DAY, DAY)
    return tmp_path


def test_hourly_mean_first_final_known_at(store):
    con = connect()
    targets.hourly_view(con, store)
    r = con.execute(
        "SELECT he, dst_flag, delivery_date, rt_first, rt_final, rt_known_at, rt_intervals, da_final"
        " FROM hourly WHERE location = 'HB_WEST'"
    ).fetchall()
    assert len(r) == 1
    he, flag, d, first, final, known, n, da = r[0]
    assert (he, flag, d, n, da) == (15, "N", DAY, 4, 30.0)
    assert first == pytest.approx(25.0)  # mean of 10, 20, 30, 40
    assert final == pytest.approx(45.0)  # correction 10 -> 90
    assert known == H + dt.timedelta(hours=1, seconds=60)  # last interval's first publication


def test_path_spread_sign_and_dart(store):
    con = connect()
    targets.hourly_view(con, store)
    targets.register_paths(con, [PathSpec(source="HB_WEST", sink="HB_NORTH")])
    da, rt, dart, dart_first, complete = con.execute(
        "SELECT da_spread, rt_spread, dart, dart_first, complete FROM path_hours"
    ).fetchall()[0]
    assert da == 15.0 and rt == pytest.approx(5.0) and dart == pytest.approx(-10.0)
    assert dart_first == pytest.approx((50 - 25) - 15)
    assert complete


def test_incomplete_hour_flagged(tmp_path):
    pubs = [H + dt.timedelta(minutes=15 * (i + 1)) for i in range(4)]
    write_vintage(
        tmp_path, "rt_spp", _rt("HB_WEST", [1, 2, 3], pubs[:3]) + _rt("HB_NORTH", [1, 1, 1, 1], pubs)
    )
    write_vintage(
        tmp_path,
        "dam_spp",
        [("spp", "HB_WEST", H, 60, 1.0, PUB_DA, 1), ("spp", "HB_NORTH", H, 60, 1.0, PUB_DA, 1)],
    )
    targets.build_hourly(tmp_path, DAY, DAY)
    con = connect()
    targets.hourly_view(con, tmp_path)
    targets.register_paths(con, [PathSpec(source="HB_WEST", sink="HB_NORTH")])
    assert con.execute("SELECT complete FROM path_hours").fetchall() == [(False,)]


def test_fall_dst_labels(tmp_path):
    day = dt.date(2026, 11, 1)
    start = he_to_utc(day, 1)
    rows = [
        ("spp", "HB_NORTH", start + dt.timedelta(hours=i), 60, 1.0, utc(2026, 10, 31, 18), 1)
        for i in range(25)
    ]
    write_vintage(tmp_path, "dam_spp", rows)
    write_vintage(tmp_path, "rt_spp", [])
    targets.build_hourly(tmp_path, day, day)
    con = connect()
    targets.hourly_view(con, tmp_path)
    labels = [
        f"{h}{f}" for h, f in con.execute("SELECT he, dst_flag FROM hourly ORDER BY hour_start").fetchall()
    ]
    assert labels[:4] == ["1N", "2N", "2Y", "3N"] and len(labels) == 25


# ---------------------------------------------------------------- benchmarks: point-in-time


def _series_con(days, known_lag_h=3, late=None):
    """24 hours a day; value_first = day index. A day is known `known_lag_h` hours after it ends."""
    con = connect()
    con.execute(
        "CREATE TABLE series (key VARCHAR, delivery_date DATE, he INTEGER, dst_flag VARCHAR,"
        " hour_start TIMESTAMPTZ, value DOUBLE, value_first DOUBLE, known_at TIMESTAMPTZ)"
    )
    rows = []
    for i, d in enumerate(days):
        known = he_to_utc(d, 24) + dt.timedelta(hours=known_lag_h + 1)
        if late and d == late:
            known += dt.timedelta(days=5)
        for he in range(1, 25):
            rows.append(("p", d, he, "N", he_to_utc(d, he), float(i), float(i), known))
    con.executemany("INSERT INTO series VALUES (?,?,?,?,?,?,?,?)", rows)
    targets.register_decisions(con, days, "09:40", 1)
    return con


def _bench(con, name, d, he=12):
    return con.execute(
        "SELECT mean, n FROM bench WHERE name = ? AND delivery_date = ? AND he = ?", [name, d, he]
    ).fetchall()


DAYS = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(20)]


def test_persistence_uses_latest_day_known_before_decision():
    con = _series_con(DAYS, known_lag_h=3)  # day k fully known at 03:00 on k+1
    benchmarks.build(con, [0.5], 3, 10, include_rt_eq_da=True)
    # decision for day 10 is 09:40 on day 9; day 8 (index 8) is the latest fully known
    assert _bench(con, "persistence", DAYS[10]) == [(8.0, 1)]
    # every forecast must only use earlier days
    t = decision_time(DAYS[10], "09:40")
    assert (
        t
        > con.execute("SELECT max(known_at) FROM series WHERE delivery_date = ?", [DAYS[8]]).fetchall()[0][0]
    )


def test_late_publication_is_not_used():
    con = _series_con(DAYS, known_lag_h=3, late=DAYS[8])
    benchmarks.build(con, [0.5], 3, 10, include_rt_eq_da=True)
    assert _bench(con, "persistence", DAYS[10]) == [(7.0, 1)]
    clim = _bench(con, "climatology", DAYS[10])
    assert clim == [(pytest.approx(sum(range(8)) / 8), 8)]  # days 0..7; day 8 not yet public


def test_climatology_requires_min_days_and_rt_eq_da_is_zero():
    con = _series_con(DAYS, known_lag_h=3)
    benchmarks.build(con, [0.05, 0.95], 5, 10, include_rt_eq_da=True)
    assert _bench(con, "climatology", DAYS[5]) == []  # 4 known days < 5
    assert _bench(con, "climatology", DAYS[6])[0][1] == 5
    assert _bench(con, "rt_eq_da", DAYS[0]) == [(0.0, 0)]
    q = con.execute(
        "SELECT q FROM bench WHERE name='climatology' AND delivery_date=? AND he=12", [DAYS[19]]
    ).fetchall()[0][0]
    assert q[0] <= q[1]


def test_climatology_fallback_window_crosses_month():
    days = [dt.date(2026, 1, 20) + dt.timedelta(days=i) for i in range(20)]  # into February
    con = _series_con(days, known_lag_h=3)
    benchmarks.build(con, [0.5], 5, 7, include_rt_eq_da=False)
    feb3 = dt.date(2026, 2, 3)  # only Feb 1 is known -> trailing window Jan 27..Feb 1 (indices 7..12)
    mean, n = _bench(con, "climatology", feb3)[0]
    assert n == 6 and mean == pytest.approx(9.5)


# ---------------------------------------------------------------- scarcity labels


def test_scarcity_labels_point_in_time(tmp_path):
    days = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(12)]
    rt, da = [], []
    for i, d in enumerate(days):
        h = he_to_utc(d, 18)
        price = 1000.0 if i == 11 else float(i)
        pub = h + dt.timedelta(hours=1, minutes=5)
        rt += [("spp", "HB_NORTH", h + dt.timedelta(minutes=15 * k), 15, price, pub, 1) for k in range(4)]
        da.append(("spp", "HB_NORTH", h, 60, 5.0, h - dt.timedelta(hours=20), 1))
    write_vintage(tmp_path, "rt_spp", rt)
    write_vintage(tmp_path, "dam_spp", da)
    targets.build_hourly(tmp_path, days[0], days[-1])
    con = connect()
    targets.hourly_view(con, tmp_path)
    targets.register_decisions(con, days, "09:40", 1)
    targets.register_scarcity(con, ["HB_NORTH"], [50], 0.9, 30, days[0], min_obs=5)
    got = dict(con.execute("SELECT target || '@' || delivery_date, value FROM scarcity").fetchall())
    assert got[f"HB_NORTH:rt_da_gt_50@{days[11]}"] == 1.0
    assert got[f"HB_NORTH:rt_da_gt_50@{days[10]}"] == 0.0
    assert got[f"HB_NORTH:rt_gt_p90@{days[11]}"] == 1.0
    # day 5 sees days 0..3 only (day 4 is not public at 09:40 on day 4): too few observations
    assert got.get(f"HB_NORTH:rt_gt_p90@{days[5]}") is None
    # day 10's threshold excludes days 9 and 10 (not yet public): 90th pct of 0..8 is 7.2 < 10
    assert got[f"HB_NORTH:rt_gt_p90@{days[10]}"] == 1.0


# ---------------------------------------------------------------- selection plumbing


def test_train_window_cannot_touch_lockbox(cfg):
    bad = cfg.stage2.model_copy(
        update={"train": DateSpan(start=dt.date(2026, 6, 1), end=dt.date(2026, 9, 2))}
    )
    with pytest.raises(ValueError, match="lockbox"):
        selection.train_days(cfg.model_copy(update={"stage2": bad}))
    assert len(selection.train_days(cfg)) == 147


def test_freeze_is_sticky(cfg, tmp_path):
    s2 = cfg.stage2.model_copy(update={"frozen_paths_file": tmp_path / "paths.yaml"})
    c = cfg.model_copy(update={"stage2": s2})
    sel = selection.Selection(
        core=["HB_WEST->HB_NORTH"],
        resource_node="X_RN->HB_NORTH",
        stats=[],
        corr={},
        screen_counts={},
        rn_screened=[],
        notes=[],
    )
    selection.freeze(c, sel)
    assert [p.name for p in selection.load_frozen(c)] == ["HB_WEST->HB_NORTH", "X_RN->HB_NORTH"]
    with pytest.raises(selection.FrozenError):
        selection.freeze(c, sel)
    selection.freeze(c, sel, force=True)


def test_decluster_keeps_highest_variance_per_cluster():
    def st(name):
        return selection.PathStats(name, "rn", 1, 1, 0, 1, 1, 1, 1, 30, 30, 1)

    corr = {
        ("a", "b"): 0.9,
        ("b", "a"): 0.9,
        ("a", "c"): 0.1,
        ("c", "a"): 0.1,
        ("b", "c"): 0.2,
        ("c", "b"): 0.2,
    }
    assert [s.path for s in selection._decluster([st("a"), st("b"), st("c")], corr, 0.7)] == ["a", "c"]


def test_trial_log_appends(tmp_path):
    p = tmp_path / "t.jsonl"
    a = trials.record(p, "k", {"x": 1}, {"r": 2})
    b = trials.record(p, "k", {"x": 1}, {"r": 3})
    lines = [json.loads(x) for x in p.read_text().splitlines()]
    assert a == b and len(lines) == 2 and lines[1]["results"] == {"r": 3}
