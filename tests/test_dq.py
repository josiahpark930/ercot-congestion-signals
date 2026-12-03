import datetime as dt

import pytest

from conftest import load_docs
from ercot_signal import dq, pipeline
from ercot_signal.asof import AsOf
from ercot_signal.config import DqRule
from ercot_signal.timeutil import decision_time

D = dt.date(2026, 7, 2)
T = decision_time(D, "09:40")
RULE = DqRule(
    source="load_fcst_fz", series="load_forecast", locations=["West"], window="delivery_day",
    max_age_min=130, min=0, max=1000,
)  # fmt: skip


def seed(cat, cfg, hours=24, posted=T - dt.timedelta(minutes=10), value=500.0):
    text = "DeliveryDate,HourEnding,North,South,West,Houston,SystemTotal,DSTFlag\n" + "".join(
        f"07/02/2026,{h}:00,1,1,{value},1,4,N\n" for h in range(1, hours + 1)
    )
    load_docs(
        cat, cfg,
        [{"source": "load_fcst_fz", "doc_id": "1", "name": "n", "posted_at": posted.isoformat(),
          "file": "a.csv", "text": text}],
    )  # fmt: skip
    pipeline.normalise(cat, cfg)


def checks(cfg, rule=RULE):
    c = cfg.model_copy(update={"dq": [rule]})
    return [f.check for f in dq.run(AsOf(cfg.data_dir, T), c, D)], c


def test_passes(cat, cfg):
    seed(cat, cfg)
    assert checks(cfg)[0] == []


@pytest.mark.parametrize(
    ("kw", "check"),
    [
        ({"hours": 23}, "completeness"),
        ({"posted": T - dt.timedelta(hours=5)}, "freshness"),
        ({"value": 5000.0}, "range"),
        ({"posted": T}, "freshness"),  # published at the decision time: invisible, so no data
    ],
)
def test_failures_block(cat, cfg, kw, check):
    seed(cat, cfg, **kw)
    found, c = checks(cfg)
    assert check in found
    with pytest.raises(dq.DqBlocked, match=check):
        dq.gate(AsOf(cfg.data_dir, T), c, D)


def test_nan_is_out_of_range(cat, cfg):
    seed(cat, cfg, value="NaN")
    assert "range" in checks(cfg)[0]


def test_duplicates_detected(cat, cfg):
    seed(cat, cfg)
    p = next(cfg.data_dir.glob("vintage/source=load_fcst_fz/*/part-*.parquet"))
    p.with_name("part-copy.parquet").write_bytes(p.read_bytes())
    assert "duplicates" in checks(cfg)[0]


def test_small_gap_tolerated_only_when_configured(cat, cfg):
    seed(cat, cfg, hours=23)
    c = cfg.model_copy(update={"dq": [RULE.model_copy(update={"max_missing": 1})]})
    assert [f.severity for f in dq.gate(AsOf(cfg.data_dir, T), c, D)] == ["warn"]


def test_warn_does_not_block(cat, cfg):
    seed(cat, cfg, hours=23)
    c = cfg.model_copy(update={"dq": [RULE.model_copy(update={"severity": "warn"})]})
    assert [f.check for f in dq.gate(AsOf(cfg.data_dir, T), c, D)] == ["completeness"]
