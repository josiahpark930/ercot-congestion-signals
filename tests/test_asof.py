import datetime as dt

import pytest

from conftest import FETCHED, load_docs, utc
from ercot_signal import pipeline
from ercot_signal.asof import AsOf, LeakageError, check_no_leakage
from ercot_signal.catalog import iso
from ercot_signal.timeutil import decision_time

HDR = "DeliveryDate,HourEnding,SettlementPoint,SettlementPointPrice,DSTFlag\n"
CORR = "DeliveryDate,DeliveryHour,SettlementPoint,SPPOriginal,SPPCorrected,PriceCorrectionTime,DSTFlag\n"
P0, P1 = utc(2026, 7, 1, 17, 33), utc(2026, 7, 3, 14, 0)


@pytest.fixture
def prices(cat, cfg):
    load_docs(
        cat,
        cfg,
        [
            {"source": "dam_spp", "doc_id": "10", "name": "DAMSPNP4190_csv", "posted_at": P0.isoformat(),
             "file": "a.csv", "text": HDR + "07/02/2026,01:00,HB_NORTH,40.0,N\n"},
            {"source": "dam_spp_corr", "doc_id": "20", "name": "pricecorrection_DAM_SPP_x_csv",
             "posted_at": P1.isoformat(), "file": "b.csv",
             "text": CORR + "07/02/2026,1,HB_NORTH,40.0,55.5,07/03/2026 10:00:00,N\n"},
        ],
    )  # fmt: skip
    pipeline.normalise(cat, cfg)
    return cfg.data_dir


def price(d, t):
    r = AsOf(d, t).values("dam_spp", series="spp", locations=["HB_NORTH"])
    return [x["value"] for x in r]


def test_strictly_before(prices):
    assert price(prices, P0) == []  # published exactly at the decision time is not visible
    assert price(prices, P0 + dt.timedelta(microseconds=1)) == [40.0]


def test_correction_appears_only_once_public_and_original_is_kept(prices):
    assert price(prices, P1) == [40.0]
    assert price(prices, P1 + dt.timedelta(seconds=1)) == [55.5]
    both = AsOf(prices, utc(2027, 1, 1)).values("dam_spp", all_vintages=True)
    assert [x["value"] for x in both] == [40.0, 55.5]


def test_fetch_time_does_not_hide_or_reveal(prices):
    """A backfill fetched in November was still public in July; fetch time is recorded separately."""
    r = AsOf(prices, P0 + dt.timedelta(hours=1)).values("dam_spp")[0]
    assert r["fetched_at"] == FETCHED > r["published_at"]


def test_naive_times_rejected(prices):
    with pytest.raises(ValueError, match="naive"):
        AsOf(prices, dt.datetime(2026, 7, 1))
    with pytest.raises(ValueError, match="naive"):
        iso(dt.datetime(2026, 7, 1))


def test_leakage_guard_fails_on_future_or_missing_publish_time():
    t = utc(2026, 7, 1)
    check_no_leakage([{"published_at": t - dt.timedelta(microseconds=1)}], t)
    for bad in (t, t + dt.timedelta(seconds=1), None, dt.datetime(2026, 6, 1)):
        with pytest.raises(LeakageError):
            check_no_leakage([{"published_at": bad}], t)


@pytest.mark.parametrize("hhmm", ["00:20", "00:56", "01:30", "09:40", "10:00"])
def test_no_feature_row_leaks_from_real_documents(store, hhmm):
    """Leakage test over every source in the recorded store, including both DST weekends."""
    seen = 0
    for day in (dt.date(2026, 3, 8), dt.date(2026, 3, 9), dt.date(2026, 11, 1), dt.date(2026, 11, 2)):
        t = decision_time(day, hhmm)
        view = AsOf(store.data_dir, t)
        for name, s in store.sources.items():
            for av in (False, True):
                for r in view.values(s.target or name, all_vintages=av):
                    seen += 1
                    assert r["published_at"] < t
                    assert r["posted_at"] <= r["published_at"]
    assert seen > 0


def test_text_gaps(cfg):
    v = AsOf(cfg.data_dir, utc(2027, 1, 1), cfg.text_gaps)
    assert not v.text_covered(utc(2026, 3, 20), utc(2026, 3, 21))
    assert v.text_covered(utc(2026, 3, 10), utc(2026, 3, 11))


def test_ops_status_not_visible_before_we_saw_it(cat, cfg):
    page = (
        b'<h1>Operations Messages</h1><td class="datetime">Jun 30, 2026 2:25:28 PM</td>'
        b'<td class="summary">msg</td><td class="type">T</td><td class="priority">Cancelled</td>'
    )
    for _ in range(2):  # capturing twice must not duplicate the message
        pipeline.store_ops(cat, page, "u", FETCHED)
    v = AsOf(cfg.data_dir, utc(2026, 7, 1))
    assert len(v.items("ops_messages")) == 1
    assert v.items("ops_status") == []
    assert AsOf(cfg.data_dir, FETCHED + dt.timedelta(seconds=1)).items("ops_status")[0]["text"] == "Cancelled"
