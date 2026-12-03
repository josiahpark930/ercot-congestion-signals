import csv
import datetime as dt
import json
import math

import numpy as np
import pydantic
import pytest

from conftest import utc
from ercot_signal import embed, extract, gold, textfeat
from ercot_signal.features import Key

PATHS = ["HB_WEST->HB_NORTH", "HB_SOUTH->HB_HOUSTON"]


def ext(sev=3, zone="West", cat="transmission_outage", rel=2, novelty="new"):
    return extract.Extraction(
        category=cat,
        equipment_type="line",
        voltage_kv=345,
        outage_type="forced",
        zone=zone,
        path_relevance=[
            {"path": PATHS[0], "relevance": rel, "rationale": "West export line"},
            {"path": PATHS[1], "relevance": 0, "rationale": "not related"},
        ],
        severity=sev,
        novelty=novelty,
    )


class FakeCaller:
    def __init__(self, result=None, tin=1000, tout=200):
        self.calls, self.result, self.tin, self.tout = 0, result or ext(), tin, tout

    def __call__(self, model, prompt, max_tokens):
        self.calls += 1
        self.last_prompt = prompt
        return self.result, self.tin, self.tout


@pytest.fixture
def llm(cfg):
    return cfg.stage4.llm


# ---------------------------------------------------------------- Part A: extraction


def test_schema_is_strict():
    with pytest.raises(pydantic.ValidationError):
        ext(sev=11)
    with pytest.raises(pydantic.ValidationError):
        extract.Extraction.model_validate({**ext().model_dump(), "event_summary": "x"})


def test_cache_key_covers_text_type_prompt_and_model():
    k = extract.cache_key("t", "Watch", "ops-v1", "m")
    assert k != extract.cache_key("t2", "Watch", "ops-v1", "m")
    assert k != extract.cache_key("t", "Advisory", "ops-v1", "m")
    assert k != extract.cache_key("t", "Watch", "ops-v2", "m")
    assert k != extract.cache_key("t", "Watch", "ops-v1", "m2")


def test_prompt_is_single_item_and_lists_paths():
    p = extract.prompt("ops-v1", "Line X tripped", "Advisory", PATHS)
    assert "Line X tripped" in p and PATHS[0] in p and "Judge only this message" in p


def test_extractor_caches_and_logs_spend(cfg, llm):
    fake = FakeCaller()
    ex = extract.Extractor(cfg.data_dir, llm, fake, PATHS)
    a, hit1 = ex.get("Line X tripped", "Advisory")
    b, hit2 = ex.get("Line X tripped", "Advisory")
    assert (hit1, hit2, fake.calls) == (False, True, 1) and a == b
    usd = 1000 / 1e6 * llm.price_in_per_mtok + 200 / 1e6 * llm.price_out_per_mtok
    assert ex.month_spend() == pytest.approx(usd)
    assert extract.cached(cfg.data_dir, llm, "Line X tripped", "Advisory") == a
    assert extract.cached(cfg.data_dir, llm, "other", "Advisory") is None


def test_run_cap_stops_before_overspending(cfg, llm):
    tiny = llm.model_copy(update={"run_cap_usd": 0.0012})
    fake = FakeCaller(tin=10_000, tout=200)  # ~$0.0011 per call
    ex = extract.Extractor(cfg.data_dir, tiny, fake, PATHS)
    out = ex.run([{"text": f"m{i}", "msg_type": "Watch"} for i in range(5)])
    assert out["done"] < 5 and ex.run_spend <= tiny.run_cap_usd
    assert fake.calls == out["done"]


def test_monthly_cap_counts_earlier_runs(cfg, llm):
    now = utc(2026, 11, 27, 12)
    (cfg.data_dir / "llm_spend.jsonl").write_text(
        json.dumps({"at": "2026-11-02T00:00:00+00:00", "usd": 49.9999})
        + "\n"
        + json.dumps({"at": "2026-10-30T00:00:00+00:00", "usd": 100.0})
        + "\n"
    )
    ex = extract.Extractor(cfg.data_dir, llm, FakeCaller(), PATHS, now=lambda: now)
    assert ex.month_spend() == pytest.approx(49.9999)  # October does not count
    with pytest.raises(extract.BudgetExceeded):
        ex.get("new message", "Watch")


# ---------------------------------------------------------------- aggregation

T = utc(2026, 6, 14, 14, 40)


class FakeAsOf:
    def __init__(self, items, covered=True):
        self._items, self.covered = items, covered

    def items(self, source, published_from=None, all_vintages=False):
        out = [i for i in self._items[source] if i["published_at"] < T]
        out = [i for i in out if published_from is None or i["published_at"] >= published_from]
        if all_vintages:
            return out
        latest = {}
        for i in sorted(out, key=lambda x: x["published_at"]):
            latest[i.get("item_id", id(i))] = i
        return list(latest.values())

    def text_covered(self, a, b):
        return self.covered


def outage(name, mw, start, published, end=None, fuel="Wind", item=None):
    return {
        "item_id": item or f"{name}|{start}",
        "valid_start": start,
        "valid_end": None,
        "published_at": published,
        "attrs": json.dumps(
            {
                "Resource Name": name,
                "Fuel Type": fuel,
                "Actual End Date": end,
                "Effective MW Reduction Due to Outage": mw,
            }
        ),
    }


def test_outage_features_active_new_zone():
    items = {
        "outages": [
            outage("WINDA", 100, utc(2026, 6, 10), utc(2026, 6, 11)),  # active, old
            outage("GASB", 50, utc(2026, 6, 13), utc(2026, 6, 14, 2), fuel="Natural Gas"),  # active, new
            outage("WINDA", 70, utc(2026, 6, 1), utc(2026, 6, 2), end="2026-06-05T10:00:00"),  # ended
            outage("WINDA", 999, utc(2026, 6, 14), T),  # published at t
            # republished in today's snapshot, but first seen days ago: not new
            outage("WINDA", 100, utc(2026, 6, 10), utc(2026, 6, 14, 5), item=f"WINDA|{utc(2026, 6, 10)}"),
        ]
    }
    f = textfeat.outage_features(FakeAsOf(items), T, {"WINDA": "West"}, 12.0)
    assert f["out_mw_total"] == 150 and f["out_mw_wind"] == 100 and f["out_mw_thermal"] == 50
    assert f["out_mw_zone_West"] == 100 and f["out_mw_zone_unknown"] == 50
    assert (f["out_new_n"], f["out_new_mw"]) == (1, 50)


def ops(text, published, kind="Advisory"):
    return {"text": text, "published_at": published, "attrs": json.dumps({"type": kind})}


def test_ops_features_gap_missing_and_llm(cfg, llm):
    cfg = cfg.model_copy(update={"stage4": cfg.stage4.model_copy(update={"extractor": "llm"})})
    keys = [Key(PATHS[0], "HB_NORTH", "HB_WEST"), Key(PATHS[1], "HB_HOUSTON", "HB_SOUTH")]
    items = {
        "ops_messages": [
            ops("Line X tripped", T - dt.timedelta(hours=2)),
            ops("Old note", T - dt.timedelta(hours=30), "Operational Information"),
            ops("Future", T),
        ]
    }
    gap = textfeat.ops_features(cfg, FakeAsOf(items, covered=False), T, keys)
    assert gap["text_gap"] == 1.0 and math.isnan(gap["ops_n"])
    miss = textfeat.ops_features(cfg, FakeAsOf(items), T, keys)
    assert (
        miss["ops_n"] == 1 and miss["ops_new_n"] == 1 and miss["ops_llm_missing"] == 1 and miss["llm"] == {}
    )
    extract.Extractor(cfg.data_dir, llm, FakeCaller(ext(sev=6)), PATHS).get("Line X tripped", "Advisory")
    got = textfeat.ops_features(cfg, FakeAsOf(items), T, keys)
    llmf = got["llm"]
    assert got["ops_llm_missing"] == 0 and llmf["llm_max_sev_new"] == 6
    assert llmf["llm_sev_decayed"] == pytest.approx(6 * math.exp(-2 / cfg.stage4.decay_hours))
    assert llmf[f"llm_zone_new_n@{PATHS[0]}"] == 1 and llmf[f"llm_zone_new_n@{PATHS[1]}"] == 0
    assert llmf[f"llm_relevance_decayed@{PATHS[1]}"] == 0
    assert got["ops_stress_new_n"] == 1  # "Advisory" is a stress type


# ---------------------------------------------------------------- Part B: embeddings


def test_day_components_point_in_time():
    rng = np.random.default_rng(0)
    texts = [f"msg {i}" for i in range(20)]
    emb = {embed.text_hash(t): rng.normal(size=8).astype(np.float32) for t in texts}
    pca = embed.fit_pca(np.stack(list(emb.values())[:15]), 3, 0)  # fitted on "training" items only
    items = [
        {"text": texts[0], "published_at": T - dt.timedelta(hours=1)},
        {"text": texts[1], "published_at": T},
    ]  # not yet public
    day = dt.date(2026, 6, 15)
    out = embed.day_components(pca, emb, items, {day: T, dt.date(2026, 7, 1): utc(2026, 6, 30)}, 24, 12)
    expected = pca.transform(emb[embed.text_hash(texts[0])][None, :])[0]
    assert np.allclose(out[day], expected)
    assert out[dt.date(2026, 7, 1)] == [0.0, 0.0, 0.0]  # nothing in its window
    with pytest.raises(ValueError):
        embed.fit_pca(np.zeros((2, 8), dtype=np.float32), 3, 0)


# ---------------------------------------------------------------- gold set


def test_gold_score(cfg, llm, tmp_path):
    cfg = cfg.model_copy(update={"stage4": cfg.stage4.model_copy(update={"extractor": "llm"})})
    extract.Extractor(cfg.data_dir, llm, FakeCaller(ext(sev=3)), PATHS).get("Line X tripped", "Advisory")
    sheet = tmp_path / "g.csv"
    cols = [
        "gold_id",
        "published_cpt",
        "msg_type",
        "text",
        *gold.FIELDS,
        *[f"relevance {p}" for p in PATHS],
        "notes",
    ]
    with sheet.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerow(
            {
                "gold_id": 1,
                "msg_type": "Advisory",
                "text": "Line X tripped",
                "category": "transmission_outage",
                "equipment_type": "line",
                "voltage_kv": "345",
                "outage_type": "forced",
                "zone": "North",
                "severity": "5",
                "novelty": "new",
                f"relevance {PATHS[0]}": "3",
                f"relevance {PATHS[1]}": "0",
            }
        )
        w.writerow(
            {
                "gold_id": 2,
                "msg_type": "Advisory",
                "text": "never extracted",
                "category": "other",
                "equipment_type": "none",
                "voltage_kv": "",
                "outage_type": "none",
                "zone": "unknown",
                "severity": "0",
                "novelty": "routine",
            }
        )
    s = gold.score(cfg, sheet, PATHS)
    assert s["labelled"] == 2 and s["not_extracted"] == 1
    assert s["category"] == 1.0 and s["zone"] == 0.0 and s["voltage_kv"] == 1.0
    assert s["severity_abs_error"] == 2 and s["relevance_abs_error"] == pytest.approx(0.5)


# ---------------------------------------------------------------- rule-based extractor


def _r(text, kind="Operational Information"):
    from ercot_signal import rules

    zones = {
        "HB_WEST->HB_NORTH": ["West", "FarWest", "North"],
        "HB_SOUTH->HB_HOUSTON": ["South", "Houston", "Coast"],
    }
    return rules.extract_rules(text, kind, list(zones), zones)


def test_rules_congestion_zone_voltage_relevance():
    e = _r("ERCOT is taking manual actions to pre-posture for a 138 KV outage in the South Coastal region.")
    assert (e.category, e.zone, e.voltage_kv, e.novelty) == ("congestion_action", "Coast", 138, "new")
    rel = {r.path: r.relevance for r in e.path_relevance}
    assert rel == {"HB_WEST->HB_NORTH": 0, "HB_SOUTH->HB_HOUSTON": 3}
    assert all(r.rationale.startswith("rule:") for r in e.path_relevance)


def test_rules_cancellation_is_an_update_with_no_relevance():
    e = _r(
        "ERCOT has cancelled the following notice: ERCOT is taking manual action for congestion in the "
        "Far West Texas region."
    )
    assert (e.category, e.zone, e.novelty, e.severity) == ("congestion_action", "FarWest", "update", 1)
    assert all(r.relevance == 0 for r in e.path_relevance)


def test_rules_routine_emergency_and_false_emergency():
    assert (
        _r("No sudden loss of generation greater than 450 MW occurred on May 1, 2026.").novelty == "routine"
    )
    e = _r(
        "ERCOT is issuing a Transmission Emergency due to the loss of generation and transmission line issues "
        "in the San Antonio and Houston area.",
        "Emergency Notice",
    )
    assert (e.category, e.zone, e.severity) == ("emergency", "South", 8)
    fix = _r(
        "Notification of Day-Ahead Market (DAM) price correction. The defect has been fixed in an emergency "
        "release.",
        "Alert",
    )
    assert fix.category == "market_or_systems" and fix.severity < 3


def test_rules_type_ladder_and_dc_tie():
    watch = _r(
        "ERCOT is issuing a Watch for the extreme cold weather system approaching the ERCOT Region.", "Watch"
    )
    assert (watch.category, watch.zone, watch.severity) == ("weather", "systemwide", 5)
    tie = _r("The DC_R (Railroad) DC Tie will be unavailable from 02/02/2026 08:00 due to a planned outage.")
    assert (tie.category, tie.equipment_type, tie.outage_type, tie.zone) == (
        "dc_tie",
        "dc_tie",
        "planned",
        "South",
    )
