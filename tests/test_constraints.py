import datetime as dt
import math

import duckdb
import pytest

from ercot_signal import constraints as cs
from ercot_signal import final
from ercot_signal.timeutil import decision_time, hours_of_day

D = dt.date(2026, 3, 20)


def write(cfg, source, month, rows):
    """rows: (location, valid_start, published_at, value), series shadow_price."""
    d = cfg.data_dir / f"vintage/source={source}/month={month}"
    d.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE t (series VARCHAR, location VARCHAR, valid_start TIMESTAMPTZ, published_at TIMESTAMPTZ,"
        " version BIGINT, value DOUBLE)"
    )
    con.executemany("INSERT INTO t VALUES ('shadow_price',?,?,?,1,?)", rows)
    con.execute(f"COPY t TO '{d}/{source}.parquet' (FORMAT parquet)")


def sced_day(day, loc, bound, pub_lag=dt.timedelta(minutes=40)):
    """Every hour of `day` has an interval for OTHER; `loc` binds in the first `bound` hours."""
    rows = []
    for i, h in enumerate(hours_of_day(day)):
        rows.append(("OTHER|X|A|B", h, h + pub_lag, 0.0))
        if i < bound:
            rows.append((loc, h, h + pub_lag, 10.0 + i))
    return rows


def test_day_rows_use_only_fully_known_days_and_published_intervals(cfg):
    t = decision_time(D, cfg.decision.time, cfg.decision.lead_days)
    rows = []
    for k in range(2, 12):  # D-2 .. D-11: binds on even days back
        rows += sced_day(D - dt.timedelta(days=k), "C1|K1|S1|S2", 3 if k % 2 == 0 else 0)
    rows += sced_day(D - dt.timedelta(days=1), "C1|K2|S1|S3", 2)  # D-1 so far (published before t)
    late = hours_of_day(D - dt.timedelta(days=1))[-1]
    rows.append(("C2|K|S|S", late, t + dt.timedelta(minutes=5), 99.0))  # published after t: invisible
    write(cfg, "sced_shadow", "2026-03", rows)
    h1 = hours_of_day(D - dt.timedelta(days=1))
    write(cfg, "dam_shadow", "2026-03", [("C1|K1|S1|S2", h1[5], t - dt.timedelta(days=1), 40.0)])
    out = {r["constraint"]: r for r in cs.day_rows(cfg, ["C1", "C2"], D, {})}
    c1, c2 = out["C1"], out["C2"]
    assert c1["bound_d2"] == 1.0 and c1["share_d2"] == pytest.approx(3 / 24)
    assert c1["rate_7d"] == pytest.approx(4 / 7)  # D-2..D-8: k = 2, 4, 6, 8 bound
    assert c1["days_since_bound"] == 1.0  # bound on D-1 so far
    assert c1["dam_hours_bound_d1"] == 1.0 and c1["dam_max_shadow_d1"] == 40.0
    assert c1["max_shadow_7d"] == 12.0
    assert c2["days_since_bound"] == 32.0 and c2["share_d1_so_far"] == 0.0
    assert math.isnan(c1["ruc_hours_latest"])  # no hourly RUC study yet


def test_outcomes_count_only_what_was_published_before_the_lockbox(cfg):
    cut = cfg.lockbox.window().start
    aug30, aug31 = dt.date(2026, 8, 30), dt.date(2026, 8, 31)
    h30, h31 = hours_of_day(aug30)[10], hours_of_day(aug31)[-1]
    write(
        cfg,
        "sced_shadow",
        "2026-08",
        [
            ("C1|K|A|B", h30, h30 + dt.timedelta(hours=1), 5.0),
            ("C2|K|A|B", h31, cut + dt.timedelta(minutes=5), 5.0),
        ],
    )
    write(cfg, "dam_shadow", "2026-08", [("C1|K|A|B", h30, h30 - dt.timedelta(hours=20), 5.0)])
    oc = cs.outcomes(cfg, ["C1", "C2"], aug30, aug31)
    assert oc["sced"] == {("C1", aug30)} and oc["dam"] == {("C1", aug30)}


def test_score_and_gate():
    import random

    from conftest import ROOT
    from ercot_signal.config import load_config

    cfg = load_config(ROOT / "config/base.yaml")
    reg, _ = cs.load_registration()
    rng = random.Random(0)
    preds = []
    for i in range(120):
        d = dt.date(2026, 5, 1) + dt.timedelta(days=i)
        for c in ("C1", "C2", "C3"):
            y = float(rng.random() < 0.3)
            preds.append(
                {
                    "constraint": c,
                    "delivery_date": d,
                    "fold": "m",
                    "y": y,
                    "model": 0.8 if y else 0.1,
                    "recent": 0.3,
                    "climatology": 0.3,
                    "dam_ref": y,
                }
            )
    s = cs.score(cfg, reg, preds)
    assert s["gate"]["pass"] and s["model"]["vs_recent"]["skill"] > 0.5
    assert s["dam_ref"]["brier"] == 0.0 and set(s["per_constraint"]) == {"C1", "C2", "C3"}
    flat = [{**p, "model": 0.3} for p in preds]
    assert not cs.score(cfg, reg, flat)["gate"]["pass"]


def test_registration_and_stamp(cfg):
    reg, h = cs.load_registration()
    assert reg["universe"]["top_n"] == 20 and len(h) == 16
    assert "constraints.py" not in {p.name for p in final.model_modules()}
    assert cs.name_of("NELRIO|BASE|A|B") == "NELRIO"
    with pytest.raises(ValueError, match="protected"):
        cs.build(cfg, reg, ["C1"], dt.date(2026, 8, 1), dt.date(2026, 9, 1))


def test_confirmation_refuses_early_and_before_the_final_test_concludes(cfg):
    import json

    from ercot_signal import weather_confirm

    with pytest.raises(weather_confirm.NotYet, match="2027-06-02"):
        cs.run_confirm(cfg, today=dt.date(2027, 6, 1))
    with pytest.raises(weather_confirm.NotYet, match="not concluded"):
        cs.run_confirm(cfg, today=dt.date(2027, 6, 2))
    p = final.scores_path(cfg, "interim")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"stamp": {}, "g1_prime": {"pass": False}}))
    with pytest.raises(weather_confirm.NotYet, match="not concluded"):
        cs.run_confirm(cfg, today=dt.date(2027, 6, 2))  # a failed interim leaves the March look to come


def test_confirmation_registration_fixes_training():
    c = cs.load_registration()[0]["confirm"]
    assert c["retrain"] == "never" and c["train"]["end"] == dt.date(2026, 8, 30)
    assert c["window"] == {"start": dt.date(2027, 3, 1), "end": dt.date(2027, 5, 31)}


def test_fit_once_trains_on_train_rows_only():
    from conftest import ROOT
    from ercot_signal.config import load_config

    cfg = load_config(ROOT / "config/base.yaml")

    def row(c, d, x, y):
        return {
            "constraint": c,
            "delivery_date": d,
            "y": y,
            "dam_ref": 0.0,
            "rate_7d": 0.5,
            "share_d1_so_far": x,
        }

    import random

    rng = random.Random(0)
    train = []
    for _ in range(400):
        x = rng.random()
        train.append(row("C1", dt.date(2026, 1, 1), x, float(x > 0.5)))
    test = [row("C1", dt.date(2027, 3, 1), 0.9, 1.0), row("C1", dt.date(2027, 3, 2), 0.1, 0.0)]
    p = cs.fit_once(cfg, train, test)
    assert p[0]["model"] > 0.8 and p[1]["model"] < 0.2
    assert p[0]["climatology"] == pytest.approx(sum(r["y"] for r in train) / len(train))
    assert p[0]["fold"] == "confirm"


def test_live_rows_hide_lockbox_publications(cfg):
    d = dt.date(2026, 12, 1)
    rows = []
    for k in range(2, 12):  # D-2 .. D-11 = Nov 29 .. Nov 20: binds on every day
        rows += sced_day(d - dt.timedelta(days=k), "C1|K|A|B", 2)
    write(cfg, "sced_shadow", "2026-11", rows)
    seen = cs.day_rows(cfg, ["C1"], d, {})[0]
    hidden = cs.day_rows(cfg, ["C1"], d, {}, cfg.lockbox.window())[0]
    assert seen["rate_30d"] == 1.0 and seen["rate_7d"] == 1.0
    assert hidden["rate_7d"] == 1.0 and hidden["rate_30d"] == 1.0  # only Nov 25-29 are visible
    lb = cfg.lockbox.window()
    visible = {r[1].astimezone(dt.UTC).date() for r in rows if not (lb.start <= r[2] < lb.end)}
    assert min(visible) >= dt.date(2026, 11, 24)
    assert hidden["days_since_bound"] == 2.0  # D-1 not published; D-2 visible
