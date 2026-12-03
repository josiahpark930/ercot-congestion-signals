"""Point-in-time text features for each delivery day, aggregated per key (path or hub).

Sources, all read through `AsOf.items` (published strictly before the decision time):
* Operations Messages: deterministic counts by ERCOT message type, plus LLM-extracted fields from
  the extraction cache (severity, category, zone, per-path relevance). If any message in the window
  has no cached extraction, the LLM features are NaN rather than silently partial.
* Unplanned resource outages (NP1-346): MW out, by fuel and by zone, and what is new since the
  previous decision. A resource's zone is the hub whose DA basis its price node tracks best on the
  Stage 2 training window.
Windows that overlap a known Operations Message gap give NaN for message features (missing is not
"no messages").
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import features, gridfeat, log, rules, targets
from .asof import AsOf
from .config import Config, DateSpan
from .db import connect
from .features import Key
from .timeutil import CPT, decision_time

TEXT_FILE = "derived/text_features.jsonl"
ZONES_FILE = "derived/resource_zones.json"
HUB_ZONE = {
    "HB_WEST": "West",
    "HB_PAN": "Panhandle",
    "HB_NORTH": "North",
    "HB_SOUTH": "South",
    "HB_HOUSTON": "Houston",
}
FUEL_GROUP = {
    "Natural Gas": "thermal",
    "Lignite": "thermal",
    "Coal": "thermal",
    "Nuclear": "thermal",
    "Wind": "wind",
    "Solar": "solar",
    "BATT": "storage",
}
STRESS_TYPES = {"Watch", "Advisory", "Alert", "Emergency Notice", "OCN"}
STRESS_CATEGORIES = {"emergency", "conservation_appeal", "capacity_or_reserves"}
LLM_FEATURES = (
    "llm_max_sev_new",
    "llm_sev_decayed",
    "llm_stress_new_n",
    "llm_tx_outage_new_n",
    "llm_new_events_n",
    "llm_zone_new_n",
    "llm_relevance_decayed",
)
OUTAGE_FEATURES = (
    "out_mw_total",
    "out_mw_thermal",
    "out_mw_wind",
    "out_mw_solar",
    "out_mw_storage",
    "out_mw_other",
    "out_new_n",
    "out_new_mw",
    "out_mw_decayed",
)


def build_zone_map(cfg: Config, min_corr: float = 0.5) -> dict[str, str]:
    """Resource name -> zone, from DA basis correlations on the training window only."""
    tr = cfg.stage2.train
    con = connect()
    targets.hourly_view(con, cfg.data_dir)
    hubs = ",".join(f"'{h}'" for h in HUB_ZONE)
    rows = con.execute(f"""
      WITH h AS (SELECT location, hour_start, da_final FROM hourly
                 WHERE delivery_date BETWEEN DATE '{tr.start}' AND DATE '{tr.end}' AND da_final IS NOT NULL),
      avg AS (SELECT hour_start, da_final AS a FROM h WHERE location = 'HB_HUBAVG'),
      hub AS (SELECT location AS hub, hour_start, da_final AS p FROM h WHERE location IN ({hubs}))
      SELECT n.location, hub.hub, corr(n.da_final - avg.a, hub.p - avg.a) AS c
      FROM h n JOIN avg USING (hour_start) JOIN hub USING (hour_start)
      WHERE n.location NOT LIKE 'HB\\_%' ESCAPE '\\' AND n.location NOT LIKE 'LZ\\_%' ESCAPE '\\'
      GROUP BY ALL""").fetchall()
    best: dict[str, tuple[str, float]] = {}
    for loc, hub, c in rows:
        if c is not None and (loc not in best or c > best[loc][1]):
            best[loc] = (hub, c)
    node_zone = {loc: HUB_ZONE[h] for loc, (h, c) in best.items() if c >= min_corr}
    names = _resource_names(cfg)
    out: dict[str, str] = {}
    for name in names:
        zs = {z for loc, z in node_zone.items() if loc == name or loc.startswith(name + "_")}
        if len(zs) == 1:
            out[name] = zs.pop()
    path = cfg.data_dir / ZONES_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "train": [str(tr.start), str(tr.end)],
                "min_corr": min_corr,
                "resources": len(names),
                "placed": len(out),
                "zones": out,
                "nodes": node_zone,
            },
            indent=1,
        )
    )
    log.info("zones_built", resources=len(names), placed=len(out))
    return out


def _resource_names(cfg: Config) -> set[str]:
    con = connect()
    files = sorted((cfg.data_dir / "items/source=outages").glob("month=*/*.parquet"))
    lst = ",".join(f"'{p}'" for p in files)
    q = f"SELECT DISTINCT json_extract_string(attrs, '$.\"Resource Name\"') FROM read_parquet([{lst}])"
    return {r[0] for r in con.execute(q).fetchall() if r[0]}


def _local(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    return dt.datetime.fromisoformat(s).replace(tzinfo=CPT).astimezone(dt.UTC)


def _decay(age_h: float, tau: float) -> float:
    return math.exp(-max(age_h, 0.0) / tau)


def outage_features(a: AsOf, t: dt.datetime, zones: dict[str, str], tau: float) -> dict[str, Any]:
    """MW out at t by fuel and zone, and new outages published since the previous decision."""
    prev = t - dt.timedelta(hours=24)
    mw: dict[str, float] = defaultdict(float)
    # Every daily snapshot republishes open outages, so "new" means first seen, not last published.
    first_seen: dict[str, dt.datetime] = {}
    for v in a.items("outages", all_vintages=True):
        if v["item_id"] not in first_seen or v["published_at"] < first_seen[v["item_id"]]:
            first_seen[v["item_id"]] = v["published_at"]
    for it in a.items("outages"):
        seen = first_seen.get(it["item_id"], it["published_at"])
        at = json.loads(it["attrs"])
        start = it["valid_start"]
        end = _local(at.get("Actual End Date")) or it["valid_end"]
        reduction = float(at.get("Effective MW Reduction Due to Outage") or 0.0)
        if start is None or start > t or (end is not None and end <= t):
            continue
        fuel = FUEL_GROUP.get(at.get("Fuel Type") or "", "other")
        zone = zones.get(at.get("Resource Name") or "", "unknown")
        mw["out_mw_total"] += reduction
        mw[f"out_mw_{fuel}"] += reduction
        mw[f"out_mw_zone_{zone}"] += reduction
        if seen >= prev:
            mw["out_new_n"] += 1
            mw["out_new_mw"] += reduction
            mw[f"out_new_mw_zone_{zone}"] += reduction
        age = (t - seen).total_seconds() / 3600
        mw["out_mw_decayed"] += reduction * _decay(age, tau)
    return dict(mw)


def ops_features(cfg: Config, a: AsOf, t: dt.datetime, keys: Sequence[Key]) -> dict[str, Any]:
    """Message counts by type (always) and LLM-derived aggregates (when every message is extracted)."""
    s4 = cfg.stage4
    lo = t - dt.timedelta(hours=s4.lookback_hours)
    prev = t - dt.timedelta(hours=24)
    out: dict[str, Any] = {"text_gap": float(not a.text_covered(lo, t))}
    keys_nan = {f"ops_{k}": math.nan for k in ("n", "new_n", "stress_new_n", "dc_tie_new_n", "llm_missing")}
    if out["text_gap"]:
        out.update(keys_nan)
        return out
    items = a.items("ops_messages", published_from=lo)
    out["ops_n"] = float(len(items))
    new = [it for it in items if it["published_at"] >= prev]
    types = [json.loads(it["attrs"]).get("type", "") for it in new]
    out["ops_new_n"] = float(len(new))
    out["ops_stress_new_n"] = float(sum(x in STRESS_TYPES for x in types))
    out["ops_dc_tie_new_n"] = float(sum(x == "DC Tie Curtailment Notice" for x in types))
    ext = [rules.lookup(cfg, it["text"], json.loads(it["attrs"]).get("type", "")) for it in items]
    missing = sum(e is None for e in ext)
    out["ops_llm_missing"] = float(missing)
    llm: dict[str, Any] = {}
    if not missing:
        sev = [
            (e.severity, (t - it["published_at"]).total_seconds() / 3600, it, e)
            for it, e in zip(items, ext, strict=True)
            if e is not None
        ]
        newx = [x for x in sev if x[2]["published_at"] >= prev]
        llm["llm_max_sev_new"] = float(max((x[0] for x in newx), default=0))
        llm["llm_sev_decayed"] = sum(s * _decay(age, s4.decay_hours) for s, age, _, _ in sev)
        llm["llm_stress_new_n"] = float(sum(x[3].category.value in STRESS_CATEGORIES for x in newx))
        llm["llm_tx_outage_new_n"] = float(sum(x[3].category.value == "transmission_outage" for x in newx))
        llm["llm_new_events_n"] = float(sum(x[3].novelty.value == "new" for x in newx))
        for key in keys:
            zs = set(s4.path_zones.get(key.name, []))
            llm[f"llm_zone_new_n@{key.name}"] = float(
                sum(x[3].zone.value in zs and x[3].novelty.value == "new" for x in newx)
            )
            llm[f"llm_relevance_decayed@{key.name}"] = sum(
                next((r.relevance for r in e.path_relevance if r.path == key.name), 0)
                * _decay(age, s4.decay_hours)
                for _, age, _, e in sev
            )
    out["llm"] = llm
    return out


def build(
    cfg: Config,
    keys: Sequence[Key],
    end: dt.date | None = None,
    token: object = None,
    out_file: str | None = None,
    days: Sequence[dt.date] | None = None,
    exclude: DateSpan | None = None,
) -> Path:
    """Write one row per (key, delivery day) of text features (`days`, `exclude` as `features.build`)."""
    s3, s4 = cfg.stage3, cfg.stage4
    end = end or s3.evaluation_end
    if days is None:
        days = DateSpan(start=s3.first_feature_day, end=end).days()
    try:
        features.check_days(cfg, days, token, exclude)
    except ValueError:
        raise ValueError("text features would reach into the lockbox") from None
    blackout = exclude.window() if exclude else None
    zpath = cfg.data_dir / ZONES_FILE
    if not zpath.exists() or "nodes" not in json.loads(zpath.read_text()):
        build_zone_map(cfg)
    zmap = json.loads(zpath.read_text())
    zones, node_zones = zmap["zones"], zmap["nodes"]
    out = cfg.data_dir / (out_file or TEXT_FILE)
    tmp = out.with_suffix(".tmp")
    n = 0
    with tmp.open("w") as f:
        for d in days:
            t = decision_time(d, cfg.decision.time, cfg.decision.lead_days)
            a = AsOf(cfg.data_dir, t, cfg.text_gaps, blackout)
            outages = outage_features(a, t, zones, s4.decay_hours)
            ops = ops_features(cfg, a, t, keys)
            llm = ops.pop("llm", {})
            ruc = gridfeat.ruc_features(a, t, d, node_zones, keys, s4.path_zones)
            ntc = gridfeat.notice_features(a, t, d, node_zones, keys, s4.path_zones)
            for key in keys:
                zs = set(s4.path_zones.get(key.name, []))
                row: dict[str, Any] = {"key": key.name, "delivery_date": d.isoformat(), **ops}
                row.update({k: outages.get(k, 0.0) for k in OUTAGE_FEATURES})
                row.update(ruc[key.name])
                row.update(ntc[key.name])
                row["out_mw_zone_matched"] = sum(
                    v for k, v in outages.items() if k.startswith("out_mw_zone_") and k[12:] in zs
                )
                row["out_new_mw_zone_matched"] = sum(
                    v for k, v in outages.items() if k.startswith("out_new_mw_zone_") and k[16:] in zs
                )
                for k in LLM_FEATURES:
                    row[k] = llm.get(k, llm.get(f"{k}@{key.name}", math.nan))
                f.write(json.dumps(row) + "\n")
                n += 1
    os.replace(tmp, out)
    log.info("text_features_built", rows=n, first=str(days[0]), last=str(days[-1]))
    return out


def load(path: Path) -> dict[tuple[str, dt.date], dict[str, Any]]:
    """{(key, delivery_date): features}."""
    out = {}
    for line in path.read_text().splitlines():
        r = json.loads(line)
        d = dt.date.fromisoformat(r.pop("delivery_date"))
        out[(r.pop("key"), d)] = r
    return out


def ops_items_for_extraction(
    cfg: Config, end: dt.date, exclude: DateSpan | None = None
) -> list[dict[str, Any]]:
    """Every distinct Operations Message (text, type) published before the end of `end`
    (and, with `exclude`, outside those days)."""
    t = decision_time(end + dt.timedelta(days=1), cfg.decision.time, cfg.decision.lead_days)
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    blackout = exclude.window() if exclude else None
    for it in AsOf(cfg.data_dir, t, blackout=blackout).items("ops_messages"):
        mt = json.loads(it["attrs"]).get("type", "")
        seen.setdefault(
            (it["text"], mt), {"text": it["text"], "msg_type": mt, "published_at": it["published_at"]}
        )
    return sorted(seen.values(), key=lambda x: x["published_at"])
