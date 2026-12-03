import datetime as dt

import duckdb
import pytest

from conftest import FETCHED, load_docs, recorded, utc
from ercot_signal import pipeline
from ercot_signal.asof import AsOf
from ercot_signal.normalise import ParseError, parse_ops

LATE = utc(2027, 1, 1)


def vals(store, source, **kw):
    return AsOf(store.data_dir, LATE).values(source, **kw)


def test_rt_fall_back_prices(store):
    """Real HB_NORTH prices from the repeated hour on 2026-11-01."""
    got = {
        r["valid_start"]: r["value"]
        for r in vals(
            store,
            "rt_spp",
            series="spp",
            locations=["HB_NORTH"],
            valid_from=utc(2026, 11, 1, 6),
            valid_to=utc(2026, 11, 1, 8),
        )
    }
    starts = [utc(2026, 11, 1, 6) + dt.timedelta(minutes=15 * i) for i in range(8)]
    assert [got[s] for s in starts] == [59.06, 56.49, 49.44, 48.33, 43.42, 44.22, 51.73, 51.95]


def test_rt_published_just_after_interval_end(store):
    """With the repeated hour resolved, every file is public shortly after its interval ends."""
    for r in vals(store, "rt_spp", series="spp", locations=["HB_NORTH"], all_vintages=True):
        if r["published_at"] < utc(2026, 11, 2) and r["published_at"] > utc(2026, 11, 1):
            lag = r["published_at"] - r["valid_end"]
            assert dt.timedelta(minutes=1) < lag < dt.timedelta(minutes=15)


def test_lz_and_energy_weighted_prices_do_not_collide(store):
    rows = vals(store, "rt_spp", locations=["LZ_NORTH"], all_vintages=True)
    assert {"spp", "spp_ew"} == {r["series"] for r in rows}
    keys = [(r["series"], r["location"], r["valid_start"], r["published_at"], r["version"]) for r in rows]
    assert len(keys) == len(set(keys))


@pytest.mark.parametrize(
    ("a", "b", "n"),
    [
        (utc(2026, 11, 1, 5), utc(2026, 11, 2, 6), 25),
        (utc(2026, 3, 8, 6), utc(2026, 3, 9, 5), 23),
    ],
)
def test_dam_dst_days_complete(store, a, b, n):
    rows = vals(store, "dam_spp", series="spp", locations=["HB_WEST"], valid_from=a, valid_to=b)
    assert len(rows) == n


def test_load_keeps_only_in_use_model_and_covers_fall_day(store):
    rows = vals(
        store,
        "load_fcst_wz",
        locations=["SystemTotal"],
        valid_from=utc(2026, 11, 1, 5),
        valid_to=utc(2026, 11, 2, 6),
        all_vintages=True,
    )
    assert len(rows) == 25


def test_wind_splits_forecast_from_actuals(store):
    rows = vals(store, "wind_region", locations=["WEST"])
    assert {"GEN", "STWPF", "COP_HSL", "WGRPP"} == {r["series"] for r in rows}
    for r in rows:  # actual generation only for hours already started
        if r["series"] == "GEN":
            assert r["valid_start"] < r["published_at"]


def test_solar_spring_hour_label(store):
    """The real file labels 01:00-02:00 as HE3; all 23 hours must map, none to a wrong instant."""
    a, b = utc(2026, 3, 8, 6), utc(2026, 3, 9, 5)
    rows = vals(store, "solar_region", series="STPPF", locations=["SYSTEM_WIDE"], valid_from=a, valid_to=b)
    assert [r["valid_start"] for r in rows] == [a + dt.timedelta(hours=i) for i in range(23)]


def test_sced_repeated_hour(store):
    rows = vals(store, "sced_shadow", series="shadow_price")
    assert any(utc(2026, 11, 1, 6) <= r["valid_start"] < utc(2026, 11, 1, 7) for r in rows)
    assert any(utc(2026, 11, 1, 7) <= r["valid_start"] < utc(2026, 11, 1, 8) for r in rows)
    assert all(r["valid_start"] < r["published_at"] for r in rows)


def test_dc_tie_types_and_repeated_rows(cat, cfg):
    """DC ties appear as LZ_DC and LZ_DCEW; one real December 2025 file repeats every row."""
    head = (
        "DeliveryDate,DeliveryHour,DeliveryInterval,SettlementPointName,SettlementPointType,"
        "SettlementPointPrice,DSTFlag\n"
    )
    rows = "06/10/2026,1,1,DC_E,LZ_DC,49.95,N\n06/10/2026,1,1,DC_E,LZ_DCEW,49.95,N\n"
    doc = {"source": "rt_spp", "doc_id": "1", "name": "n", "posted_at": "2026-06-10T05:17:00+00:00",
           "file": "x.csv", "text": head + rows + rows}  # fmt: skip
    load_docs(cat, cfg, [doc])
    assert pipeline.normalise(cat, cfg) == {"rt_spp": 2}


def test_rebuild_keeps_old_and_reproduces(cat, cfg):
    load_docs(cat, cfg, recorded())
    first = pipeline.normalise(cat, cfg)
    pipeline.rebuild(cat, cfg, "rt_spp", "s1")
    again = pipeline.normalise(cat, cfg)
    assert again == {k: first[k] for k in ("rt_spp", "rt_spp_corr")}
    assert list(cfg.data_dir.glob("superseded/s1/vintage/source=rt_spp/*/part-*.parquet"))


def test_reingestion_is_idempotent(cat, cfg):
    load_docs(cat, cfg, recorded())
    pipeline.normalise(cat, cfg)
    files = {p: p.stat().st_mtime_ns for p in cfg.data_dir.glob("vintage/**/*.parquet")}
    load_docs(cat, cfg, recorded())
    assert pipeline.normalise(cat, cfg) == {}
    assert files == {p: p.stat().st_mtime_ns for p in cfg.data_dir.glob("vintage/**/*.parquet")}


def test_crash_between_write_and_ledger_does_not_duplicate(cat, cfg):
    load_docs(cat, cfg, recorded())
    first = pipeline.normalise(cat, cfg)
    cat.db.execute("UPDATE docs SET part=NULL")
    assert pipeline.normalise(cat, cfg) == first
    n, k = duckdb.sql(
        f"""SELECT count(*), count(DISTINCT (series, location, valid_start, published_at, version))
        FROM read_parquet('{cfg.data_dir}/vintage/source=rt_spp/*/*.parquet')"""
    ).fetchall()[0]
    assert n == k > 0


def test_unmappable_hour_writes_nothing(cat, cfg):
    bad = {
        "source": "dam_spp", "doc_id": "1", "name": "n", "posted_at": "2026-03-07T18:00:00+00:00",
        "file": "x.csv",
        "text": "DeliveryDate,HourEnding,SettlementPoint,SettlementPointPrice,DSTFlag\n"
        "03/08/2026,03:00,HB_NORTH,1.0,N\n",
    }  # fmt: skip
    load_docs(cat, cfg, [bad])
    with pytest.raises(ParseError, match="unmappable"):
        pipeline.normalise(cat, cfg)
    assert not list(cfg.data_dir.glob("vintage/**/part-*.parquet"))


PAGE = """<h1>Operations Messages</h1><tr><td class="datetime">{when}</td>
<td class="summary"> ERCOT is taking <b>manual</b> action &amp; so on. </td>
<td class="type">Operational Information</td> <td class="priority">{status}</td></tr>"""


def ops(when, status, fetched=FETCHED):
    return parse_ops(PAGE.format(when=when, status=status).encode(), fetched)


def test_ops_message_and_status_have_separate_publish_times():
    m1, s1 = ops("Jun 30, 2026 2:25:28 PM", "Active")
    m2, s2 = ops("Jun 30, 2026 2:25:28 PM", "Cancelled")
    assert m1[0]["published_at"] == utc(2026, 6, 30, 19, 25, 28)
    assert m1[0]["text"] == "ERCOT is taking manual action & so on."
    assert m1[0]["item_id"] == m2[0]["item_id"]  # status edits do not create a new message
    assert s1[0]["published_at"] == s2[0]["published_at"] == FETCHED


def test_ops_repeated_hour_uses_later_instant():
    m, _ = ops("Nov 1, 2026 1:30:00 AM", "Active")
    assert m[0]["published_at"] == utc(2026, 11, 1, 7, 30)


def test_ops_rejects_other_pages():
    with pytest.raises(ParseError):
        parse_ops(b"<html>maintenance</html>", FETCHED)
