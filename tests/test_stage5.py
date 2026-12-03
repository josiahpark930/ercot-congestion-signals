import datetime as dt
import math
import random

import pytest

from ercot_signal import ablation, metrics


def test_bootstrap_identical_and_better():
    rng = random.Random(0)
    ref = [rng.uniform(1, 3) for _ in range(120)]
    assert metrics.block_bootstrap_skill(ref, ref, 200, 7, 1, 0.95) == (0.0, 0.0, 0.0)
    better = [x * 0.8 for x in ref]
    pt, lo, hi = metrics.block_bootstrap_skill(better, ref, 200, 7, 1, 0.95)
    assert pt == pytest.approx(0.2) and lo == pytest.approx(0.2) and hi == pytest.approx(0.2)
    noisy = [x * rng.uniform(0.5, 1.5) for x in ref]
    pt, lo, hi = metrics.block_bootstrap_skill(noisy, ref, 500, 7, 1, 0.95)
    assert lo < pt < hi


def test_bootstrap_is_paired_and_seeded():
    a = [1.0, 2.0, 3.0, 4.0] * 10
    b = [2.0, 2.0, 2.0, 2.0] * 10
    assert metrics.block_bootstrap_skill(a, b, 100, 3, 5, 0.9) == metrics.block_bootstrap_skill(
        a, b, 100, 3, 5, 0.9
    )


def test_diebold_mariano_sign_and_significance():
    rng = random.Random(1)
    ref = [rng.gauss(10, 2) for _ in range(150)]
    better = [x - 1 + rng.gauss(0, 0.3) for x in ref]
    stat, p = metrics.diebold_mariano(better, ref, 7)
    assert stat < 0 and p < 0.001
    same = [x + rng.gauss(0, 0.3) for x in ref]
    _, p2 = metrics.diebold_mariano(same, ref, 7)
    assert p2 > 0.01
    # constant differences: NaN, never a false "significant"
    assert math.isnan(metrics.diebold_mariano([1.0, 1.0, 1.0], [1.0, 1.0, 1.0], 2)[1])


def test_placebo_uses_only_earlier_days():
    days = [dt.date(2026, 5, 1) + dt.timedelta(days=i) for i in range(60)]
    m = ablation.placebo_map(days, 3, 13)
    assert m == ablation.placebo_map(days, 3, 13)
    for d, src in m.items():
        assert 3 <= (d - src).days <= 33
    assert days[0] not in m and days[2] not in m and days[3] in m


def test_groups():
    assert ablation.group_of("he") == "calendar"
    assert ablation.group_of("load_sys_rev") == "forecasts"
    assert ablation.group_of("dart_lag") == "market_lags"
    assert ablation.group_of("out_new_mw") == "text_a_outages"
    assert ablation.group_of("llm_zone_new_n") == "text_a_messages"
    assert ablation.group_of("emb_3") == "text_b_embeddings"


def _res(rt, md, fund, placebo):
    def c(lo):
        return {"skill": lo, "ci": [lo, lo + 0.1], "dm": 0, "p": 1}

    return {
        "plus_ab": {"vs_rt_eq_da": c(rt), "vs_market_dist": c(md), "vs_fundamentals": c(fund)},
        "placebo_ab": {"vs_fundamentals": c(placebo)},
    }


def test_gate_g1(cfg):
    core = cfg.stage5.g1.core_paths
    good = {"dart": {p: _res(0.2, 0.05, 0.03, -0.01) for p in core}}
    g = ablation.gate_g1(cfg, good)
    assert g["spec_pass"] and g["strict_pass"]
    # beats RT=DA everywhere but adds nothing over fundamentals: spec passes, strict fails
    weak = {"dart": {p: _res(0.2, -0.1, -0.02, -0.02) for p in core}}
    g = ablation.gate_g1(cfg, weak)
    assert g["spec_pass"] and not g["strict_pass"]
    # placebo keeps the gain on 2 of 4 paths: both fail
    leak = {"dart": {p: _res(0.2, 0.05, 0.03, 0.02 if i < 2 else -0.01) for i, p in enumerate(core)}}
    g = ablation.gate_g1(cfg, leak)
    assert not g["spec_pass"] and not g["strict_pass"]
