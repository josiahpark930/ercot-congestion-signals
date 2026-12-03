import datetime as dt

import numpy as np
import pytest

from ercot_signal import features, lockbox, models, walkforward

P = {"n_estimators": 60, "learning_rate": 0.05, "num_leaves": 7, "min_child_samples": 20}


def test_lockbox_opens_once(cfg):
    with pytest.raises(lockbox.LockboxError, match="clean commit"):
        lockbox.open_once(cfg, "x", code="abc-dirty")
    t = lockbox.open_once(cfg, "final", code="abc")
    assert lockbox.record_path(cfg).exists() and t.code == "abc"
    assert lockbox.open_once(cfg, "final", code="abc") == t  # identical re-run allowed
    with pytest.raises(lockbox.LockboxError, match="already opened"):
        lockbox.open_once(cfg, "final", code="def")  # new code after looking
    tweaked = cfg.model_copy(update={"stage3": cfg.stage3.model_copy(update={"seed": 1})})
    with pytest.raises(lockbox.LockboxError, match="already opened"):
        lockbox.open_once(tweaked, "final", code="abc")  # new config after looking


def test_lockbox_folds_need_a_token(cfg):
    months = cfg.stage5b.lockbox_months
    with pytest.raises(ValueError, match="lockbox"):
        walkforward.folds(cfg, months, cfg.lockbox.end)
    fl = walkforward.folds(cfg, months, cfg.lockbox.end, token=object())
    assert [f.start for f in fl] == [dt.date(2026, 9, 1), dt.date(2026, 10, 1), dt.date(2026, 11, 1)]
    assert fl[-1].end == cfg.lockbox.end
    dev = walkforward.folds(cfg, cfg.stage5b.dev_months, cfg.stage2.train.end)
    assert dev[0].train_end == dt.date(2026, 1, 29) and dev[-1].end == dt.date(2026, 4, 30)


def test_feature_build_refuses_lockbox_without_token(cfg):
    with pytest.raises(ValueError, match="lockbox"):
        features.build(cfg, [], cfg.lockbox.end)


def test_anchored_stays_at_market_without_signal_and_learns_a_real_shift():
    rng = np.random.default_rng(0)
    n, taus = 800, [0.1, 0.5, 0.9]
    base = np.tile([-5.0, 0.0, 5.0], (n, 1))
    noise = rng.normal(size=(n, 3))
    y = rng.normal(scale=4, size=n)
    flat = models.AnchoredQuantile(taus, P, 0, ["a", "b", "c"]).fit(noise, y, base).predict(noise, base)
    assert np.abs(flat - base).mean() < 1.5  # no signal: close to the market
    x = rng.normal(size=(n, 3))
    y2 = y + 6 * (x[:, 0] > 0)
    shifted = models.AnchoredQuantile(taus, P, 0, ["a", "b", "c"]).fit(x, y2, base).predict(x, base)
    assert shifted[x[:, 0] > 0, 1].mean() - shifted[x[:, 0] <= 0, 1].mean() > 3
    assert (np.diff(shifted, axis=1) >= 0).all()


def test_final_test_registration_cannot_touch_lockbox(cfg):
    ft = cfg.final_test
    ft.check(cfg.lockbox)  # the committed registration is valid
    late_train = ft.model_copy(update={"dev": ft.dev.model_copy(update={"train_end": dt.date(2026, 9, 15)})})
    with pytest.raises(ValueError, match="lockbox days"):
        late_train.check(cfg.lockbox)
    early_test = ft.model_copy(
        update={"dev": ft.dev.model_copy(update={"test_start": dt.date(2026, 11, 30)})}
    )
    with pytest.raises(ValueError, match="9 days"):
        early_test.check(cfg.lockbox)
