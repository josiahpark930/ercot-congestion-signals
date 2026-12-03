"""Fundamentals features for one delivery day, built only from what was public before its decision time.

Forecasts (load, wind, solar) and constraint data come through `AsOf`. Lagged prices come from the
derived hourly table using only first-published values with `known_at` strictly before the decision
time, and pass the same leakage check.

One row per (key, delivery hour). A key is a path (spread = sink - source) or a hub (spread = price).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from . import log, targets
from .asof import AsOf, check_no_leakage
from .config import Config, DateSpan, PathSpec, Span
from .db import connect
from .timeutil import decision_time, hour_map

FEATURES_FILE = "derived/features.jsonl"

# (source, series, location) -> feature name; forecasts for the delivery hour.
FORECASTS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "load_sys": ("load_fcst_wz", "load_forecast", ("SystemTotal",)),
    "load_west": ("load_fcst_wz", "load_forecast", ("West", "FarWest")),
    "load_north": ("load_fcst_fz", "load_forecast", ("North",)),
    "load_houston": ("load_fcst_fz", "load_forecast", ("Houston",)),
    "load_south": ("load_fcst_fz", "load_forecast", ("South",)),
    "wind_sys": ("wind_region", "STWPF", ("SYSTEM_WIDE",)),
    "wind_west": ("wind_region", "STWPF", ("WEST",)),
    "wind_pan": ("wind_region", "STWPF", ("PANHANDLE",)),
    "wind_south": ("wind_region", "STWPF", ("SOUTH",)),
    "wind_coastal": ("wind_region", "STWPF", ("COASTAL",)),
    "solar_sys": ("solar_region", "STPPF", ("SYSTEM_WIDE",)),
    "solar_farwest": ("solar_region", "STPPF", ("FarWest",)),
}
REVISED = ("load_sys", "wind_sys", "solar_sys", "netload_sys", "netload_west")


@dataclass(frozen=True)
class Key:
    """A forecast target: a path, or a hub (source None)."""

    name: str
    sink: str
    source: str | None = None


def keys_for(paths: Sequence[PathSpec], hubs: Sequence[str]) -> list[Key]:
    """Paths followed by hubs."""
    return [Key(p.name, p.sink, p.source) for p in paths] + [Key(h, h) for h in hubs]


def _forecasts(a: AsOf, hours: list[dt.datetime]) -> dict[dt.datetime, dict[str, float]]:
    lo, hi = hours[0], hours[-1] + dt.timedelta(hours=1)
    out: dict[dt.datetime, dict[str, float]] = defaultdict(dict)
    cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for name, (src, series, locs) in FORECASTS.items():
        rows = cache.setdefault((src, series), a.values(src, series=series, valid_from=lo, valid_to=hi))
        by_hour: dict[dt.datetime, dict[str, float]] = defaultdict(dict)
        for r in rows:
            if r["location"] in locs and r["value"] is not None:
                by_hour[r["valid_start"]][r["location"]] = float(r["value"])
        for h in hours:
            got = by_hour.get(h, {})
            out[h][name] = sum(got.values()) if len(got) == len(locs) else math.nan
    for h in hours:
        f = out[h]
        f["netload_sys"] = f["load_sys"] - f["wind_sys"] - f["solar_sys"]
        f["netload_west"] = f["load_west"] - f["wind_west"] - f["solar_farwest"]
    return out


def _congestion(a: AsOf, t: dt.datetime, hours: list[dt.datetime], lookback_h: int) -> dict[str, Any]:
    """DAM constraints for the same hours one day earlier (D-1, public), and SCED just before t."""
    prev = [h - dt.timedelta(days=1) for h in hours]
    dam = a.values(
        "dam_shadow", series="shadow_price", valid_from=min(prev), valid_to=max(prev) + dt.timedelta(hours=1)
    )
    by_h: dict[dt.datetime, list[float]] = defaultdict(list)
    for r in dam:
        if r["value"] and r["value"] > 0:
            by_h[r["valid_start"]].append(float(r["value"]))
    sced = a.values(
        "sced_shadow", series="shadow_price", valid_from=t - dt.timedelta(hours=lookback_h), valid_to=t
    )
    binding = [r for r in sced if r["value"] and r["value"] > 0]
    n_int = len({r["valid_start"] for r in sced}) or 1
    return {
        "dam_prev": {h: by_h.get(p, []) for h, p in zip(hours, prev, strict=True)},
        "sced_n_binding": float(len({r["location"].split("|")[0] for r in binding})),
        "sced_shadow_mean": sum(float(r["value"]) for r in binding) / n_int,
        "sced_shadow_max": max((float(r["value"]) for r in binding), default=0.0),
    }


def _prices(
    con: duckdb.DuckDBPyConnection, locs: Sequence[str], t: dt.datetime, days_back: int, delivery: dt.date
) -> dict[tuple[str, dt.datetime], dict[str, Any]]:
    """First-published hourly prices known before t, for the previous `days_back` days and D-1."""
    names = ",".join(f"'{x}'" for x in locs)
    cur = con.execute(
        f"""SELECT location, hour_start, delivery_date, he, da_first, da_known_at,
              CASE WHEN rt_intervals = 4 AND rt_known_at < ? THEN rt_first END AS rt_first,
              CASE WHEN rt_intervals = 4 AND rt_known_at < ? THEN rt_known_at END AS rt_known_at
            FROM hourly WHERE location IN ({names}) AND da_known_at < ?
              AND delivery_date >= ? AND delivery_date < ?""",
        [t, t, t, delivery - dt.timedelta(days=days_back), delivery],
    )
    cols = [c[0] for c in cur.description or []]
    rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    check_no_leakage([{"published_at": r["da_known_at"]} for r in rows], t)
    check_no_leakage([{"published_at": r["rt_known_at"]} for r in rows if r["rt_known_at"]], t)
    return {(r["location"], r["hour_start"]): r for r in rows}


def _spread(p: dict[tuple[str, dt.datetime], dict[str, Any]], k: Key, h: dt.datetime, col: str) -> float:
    s = p.get((k.sink, h), {}).get(col)
    if s is None:
        return math.nan
    if k.source is None:
        return float(s)
    o = p.get((k.source, h), {}).get(col)
    return math.nan if o is None else float(s) - float(o)


def _mean(xs: Sequence[float]) -> float:
    v = [x for x in xs if not math.isnan(x)]
    return sum(v) / len(v) if v else math.nan


def _std(xs: Sequence[float]) -> float:
    v = [x for x in xs if not math.isnan(x)]
    if len(v) < 2:
        return math.nan
    m = sum(v) / len(v)
    return math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))


def day_rows(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    delivery: dt.date,
    keys: Sequence[Key],
    blackout: Span | None = None,
) -> list[dict[str, Any]]:
    """Feature rows for every key and hour of a delivery day (`blackout`: publications to hide)."""
    s3 = cfg.stage3
    t = decision_time(delivery, cfg.decision.time, cfg.decision.lead_days)
    hmap = hour_map(delivery)
    hours = [h for _, _, h in hmap]
    now = AsOf(cfg.data_dir, t, cfg.text_gaps, blackout)
    before = AsOf(cfg.data_dir, t - dt.timedelta(hours=s3.revision_hours), cfg.text_gaps, blackout)
    fc, fc_old = _forecasts(now, hours), _forecasts(before, hours)
    cong = _congestion(now, t, hours, s3.sced_lookback_hours)
    locs = sorted({x for k in keys for x in (k.sink, k.source) if x})
    prices = _prices(con, locs, t, 9, delivery)
    netload = [fc[h]["netload_sys"] for h in hours]
    evening = [fc[h]["netload_sys"] for h, (he, _, _) in zip(hours, hmap, strict=True) if 18 <= he <= 21]
    he16 = [fc[h]["netload_sys"] for h, (he, _, _) in zip(hours, hmap, strict=True) if he == 16]
    day_common = {
        "netload_sys_daymax": max((x for x in netload if not math.isnan(x)), default=math.nan),
        "evening_ramp": (max(evening) - he16[0]) if evening and he16 else math.nan,
        "wind_sys_daymin": min(
            (fc[h]["wind_sys"] for h in hours if not math.isnan(fc[h]["wind_sys"])), default=math.nan
        ),
        "sced_n_binding": cong["sced_n_binding"],
        "sced_shadow_mean": cong["sced_shadow_mean"],
        "sced_shadow_max": cong["sced_shadow_max"],
        "dow": float(delivery.weekday()),
        "month": float(delivery.month),
        "holiday_or_weekend": float(delivery in s3.holidays or delivery.weekday() >= 5),
    }
    # Most recent RT hours public before t (the morning of D-1): live state.
    recent_hours = sorted({h for (_, h), r in prices.items() if r["rt_first"] is not None})[-6:]
    out = []
    for i, (he, flag, h) in enumerate(hmap):
        f = fc[h]
        row: dict[str, Any] = {
            "delivery_date": delivery,
            "he": he,
            "dst_flag": flag,
            "hour_start": h,
            "decision_time": t,
            **day_common,
        }
        row.update({k: f[k] for k in (*FORECASTS, "netload_sys", "netload_west")})
        for k in REVISED:
            row[f"{k}_rev"] = f[k] - fc_old[h][k]
        prev_h = hours[i - 1] if i else None
        row["netload_ramp"] = f["netload_sys"] - fc[prev_h]["netload_sys"] if prev_h else math.nan
        dam = cong["dam_prev"][h]
        row["dam_prev_n_binding"] = float(len(dam))
        row["dam_prev_shadow_sum"] = sum(dam)
        same_he = [h - dt.timedelta(days=n) for n in range(1, 9)]
        for key in keys:
            r = dict(row)
            r["key"] = key.name
            darts = [
                _spread(prices, key, x, "rt_first") - _spread(prices, key, x, "da_first") for x in same_he
            ]
            known = [d for d in darts if not math.isnan(d)]
            r["dart_lag"] = known[0] if known else math.nan
            r["dart_mean7_he"] = _mean(darts[:7])
            r["dart_std7_he"] = _std(darts[:7])
            r["da_spread_prev"] = _spread(prices, key, h - dt.timedelta(days=1), "da_first")
            r["da_spread_mean7_he"] = _mean([_spread(prices, key, x, "da_first") for x in same_he[:7]])
            r["rt_spread_lag"] = next(
                (v for v in (_spread(prices, key, x, "rt_first") for x in same_he) if not math.isnan(v)),
                math.nan,
            )
            r["dart_recent6h"] = _mean(
                [
                    _spread(prices, key, x, "rt_first") - _spread(prices, key, x, "da_first")
                    for x in recent_hours
                ]
            )
            r["rt_spread_recent6h"] = _mean([_spread(prices, key, x, "rt_first") for x in recent_hours])
            out.append(r)
    return out


def check_days(cfg: Config, days: Sequence[dt.date], token: object, exclude: DateSpan | None) -> None:
    """Refuse lockbox days without a token, and days after the lockbox unless it is excluded."""
    lb = cfg.lockbox
    after = any(d >= lb.start for d in days)
    inside = any(lb.start <= d <= lb.end for d in days)
    if token is None and after and (inside or exclude != lb):
        raise ValueError("features would reach into the lockbox")


def build(
    cfg: Config,
    keys: Sequence[Key],
    end: dt.date | None = None,
    token: object = None,
    out_file: str | None = None,
    days: Sequence[dt.date] | None = None,
    exclude: DateSpan | None = None,
) -> Path:
    """Write feature rows for `days` (default: first_feature_day to `end` or evaluation_end).

    `exclude` (the lockbox) removes those delivery days from every price read and hides everything
    published during them, so days after the lockbox can be built without touching it.
    """
    s3 = cfg.stage3
    end = end or s3.evaluation_end
    if days is None:
        days = DateSpan(start=s3.first_feature_day, end=end).days()
    check_days(cfg, days, token, exclude)
    con = connect()
    targets.hourly_view(con, cfg.data_dir, (exclude.start, exclude.end) if exclude else None)
    blackout = exclude.window() if exclude else None
    out = cfg.data_dir / (out_file or FEATURES_FILE)
    tmp = out.with_suffix(".tmp")
    n = 0
    with tmp.open("w") as f:
        for d in days:
            for r in day_rows(cfg, con, d, keys, blackout):
                f.write(json.dumps(r, default=_enc) + "\n")
                n += 1
    os.replace(tmp, out)
    log.info("features_built", rows=n, first=str(days[0]), last=str(days[-1]), keys=[k.name for k in keys])
    return out


def _enc(x: Any) -> Any:
    if isinstance(x, dt.datetime):
        return x.isoformat()
    if isinstance(x, dt.date):
        return x.isoformat()
    raise TypeError(type(x))


def load(path: Path) -> list[dict[str, Any]]:
    """Read the feature file (NaN round-trips as NaN)."""
    rows = []
    with path.open() as f:
        for line in f:
            r = json.loads(line)
            r["delivery_date"] = dt.date.fromisoformat(r["delivery_date"])
            r["hour_start"] = dt.datetime.fromisoformat(r["hour_start"])
            r["decision_time"] = dt.datetime.fromisoformat(r["decision_time"])
            rows.append(r)
    return rows
