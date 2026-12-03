import datetime as dt
import math

import numpy as np
import pytest

from conftest import utc
from ercot_signal import features, models, targets, walkforward
from ercot_signal.normalise import connect
from ercot_signal.timeutil import decision_time, he_to_utc
from test_stage2 import write_vintage

TAUS = [0.05, 0.5, 0.95]
P = {"n_estimators": 30, "learning_rate": 0.1, "num_leaves": 7, "min_child_samples": 10}


def _data(n=400, seed=0):
    rng = np.random.default_rng(seed)
    X = rng.normal(size=(n, 3))
    y = 5 * X[:, 0] + rng.normal(size=n)
    X[::17, 1] = np.nan
    return X, y


# ---------------------------------------------------------------- models


def test_weighted_quantiles():
    v = np.array([3.0, 1.0, 2.0, 4.0])
    eq = models.weighted_quantiles(v, np.ones((1, 4)), [0.25, 0.5, 1.0])
    assert eq.tolist() == [[1.0, 2.0, 4.0]]
    point = models.weighted_quantiles(v, np.array([[0, 0, 1.0, 0]]), [0.05, 0.95])
    assert point.tolist() == [[2.0, 2.0]]


def test_lgbm_quantiles_sorted_and_deterministic():
    X, y = _data()
    names = ["a", "b", "c"]
    q1 = models.LgbmQuantile(TAUS, P, 1, names).fit(X, y).predict(X)
    q2 = models.LgbmQuantile(TAUS, P, 1, names).fit(X, y).predict(X)
    assert np.array_equal(q1, q2)
    assert (np.diff(q1, axis=1) >= 0).all()
    inside = ((y >= q1[:, 0]) & (y <= q1[:, 2])).mean()
    assert 0.75 < inside <= 1.0


def test_monotone_rejects_unknown_feature():
    with pytest.raises(ValueError, match="unknown"):
        models.LgbmBinary(P, 1, ["a"], {"zzz": 1})


def test_monotone_constraint_holds():
    X, y = _data()
    p = models.LgbmBinary(P, 1, ["a", "b", "c"], {"a": 1}).fit(X, (y > 3).astype(float))
    grid = np.zeros((50, 3))
    grid[:, 0] = np.linspace(-3, 3, 50)
    assert (np.diff(p.predict(grid)) >= -1e-12).all()


def test_qrf_learns_a_step():
    rng = np.random.default_rng(1)
    X = rng.uniform(-1, 1, size=(500, 1))
    y = np.where(X[:, 0] > 0, 10.0, 0.0) + rng.normal(scale=0.1, size=500)
    q = models.Qrf([0.5], {"n_estimators": 30, "min_samples_leaf": 10, "max_features": 1.0}, 0).fit(X, y)
    pred = q.predict(np.array([[-0.5], [0.5]]))[:, 0]
    assert abs(pred[0]) < 0.5 and abs(pred[1] - 10) < 0.5


def test_ridge_quantile_shift():
    X, y = _data()
    q = models.RidgeQuantile(TAUS, 1.0).fit(X, y).predict(X)
    assert (np.diff(q, axis=1) > 0).all()


def test_two_part_falls_back_when_tail_is_small():
    X, y = _data()
    tp = models.TwoPart(100.0, P, 1, ["a", "b", "c"]).fit(X, y)  # no |y| >= 100
    out = tp.predict(X[:5])
    assert (out["p_up"] == 0).all() and (out["size_up"] == 0).all()
    tp = models.TwoPart(5.0, P, 1, ["a", "b", "c"]).fit(X, y)
    out = tp.predict(X)
    assert out["p_up"][X[:, 0] > 1.5].mean() > out["p_up"][X[:, 0] < -1.5].mean()


def test_logistic_ridge_one_class():
    X, _ = _data(50)
    assert (models.LogisticRidge(1.0).fit(X, np.zeros(50)).predict(X) == 0).all()


# ---------------------------------------------------------------- folds and purge


def test_folds_respect_lockbox_and_purge(cfg):
    fl = walkforward.folds(cfg)
    assert [f.month for f in fl] == ["2026-05", "2026-06", "2026-07", "2026-08"]
    assert fl[0].train_end == dt.date(2026, 4, 28) and fl[-1].end == dt.date(2026, 8, 31)
    assert fl[0].train_cutoff == decision_time(dt.date(2026, 5, 1), "09:40")
    bad = cfg.stage3.model_copy(update={"test_months": ["2026-09"], "evaluation_end": dt.date(2026, 9, 30)})
    with pytest.raises(ValueError, match="lockbox"):
        walkforward.folds(cfg.model_copy(update={"stage3": bad}))


def test_split_excludes_purged_and_late_targets(cfg):
    fold = walkforward.folds(cfg)[0]
    h = [utc(2026, 4, 20, 17), utc(2026, 4, 30, 17), utc(2026, 4, 27, 17), utc(2026, 5, 2, 17)]
    rows = [{"delivery_date": x.date(), "hour_start": x} for x in h]
    tgt = {
        h[0]: (1.0, utc(2026, 4, 21)),
        h[1]: (1.0, utc(2026, 5, 1)),
        h[2]: (1.0, fold.train_cutoff),  # public exactly at the cutoff: not usable
        h[3]: (1.0, utc(2026, 5, 3)),
    }
    tr, te = walkforward._split(rows, tgt, fold)
    assert [r["hour_start"] for r in tr] == [h[0]]
    assert [r["hour_start"] for r in te] == [h[3]]


# ---------------------------------------------------------------- features are point-in-time

D = dt.date(2026, 1, 10)


def test_features_use_only_what_was_public(cfg):
    t = decision_time(D, "09:40")
    h = he_to_utc(D, 12)
    load = [
        ("load_forecast", "SystemTotal", h, 60, v, p, i)
        for i, (v, p) in enumerate(
            [(100.0, t - dt.timedelta(hours=30)), (110.0, t - dt.timedelta(hours=1)), (999.0, t)]
        )
    ]
    write_vintage(cfg.data_dir, "load_fcst_wz", load)
    d1, d2 = he_to_utc(D - dt.timedelta(days=1), 12), he_to_utc(D - dt.timedelta(days=2), 12)
    da = [
        ("spp", "HB_NORTH", d2, 60, 30.0, d2 - dt.timedelta(hours=20), 1),
        ("spp", "HB_NORTH", d1, 60, 35.0, d1 - dt.timedelta(hours=20), 1),
    ]
    rt = [
        ("spp", "HB_NORTH", x + dt.timedelta(minutes=15 * k), 15, v, x + dt.timedelta(minutes=65), 1)
        for x, v in ((d2, 40.0), (d1, 500.0))
        for k in range(4)
    ]
    write_vintage(cfg.data_dir, "dam_spp", da)
    write_vintage(cfg.data_dir, "rt_spp", rt)
    targets.build_hourly(cfg.data_dir, D - dt.timedelta(days=3), D)
    con = connect()
    targets.hourly_view(con, cfg.data_dir)
    rows = features.day_rows(cfg, con, D, [features.Key("HB_NORTH", "HB_NORTH")])
    r = next(x for x in rows if x["he"] == 12)
    assert r["load_sys"] == 110.0  # the forecast published at t is not visible
    assert r["load_sys_rev"] == pytest.approx(10.0)  # vs the vintage public 24 h earlier
    assert r["da_spread_prev"] == 35.0  # D-1 DA is public at a D-1 morning decision
    assert r["dart_lag"] == pytest.approx(10.0)  # D-1 HE12 RT is not yet public; D-2 is
    assert r["rt_spread_lag"] == pytest.approx(40.0)
    assert math.isnan(r["wind_sys"])  # no data -> NaN, never a guess
    assert len(rows) == 24
