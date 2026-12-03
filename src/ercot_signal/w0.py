"""Side project 2, step W0: ERCOT's own renewable-forecast uncertainty (`config/side_weather_w0.yaml`).

Features, as of each decision time:
* gap: central minus cautious (P80) forecast for D, hourly and as the day's mean, by region;
* recent error: actual generation minus the forecast that stood at each earlier day's decision time,
  over the 7 most recent days whose actuals were published before this decision (MAE and bias).

The screen compares the market-anchored model with fundamentals alone, fundamentals plus W0, and a
placebo (W0 from a random day 3-33 days earlier) on the Stage 3 walk-forward months, scored only on
outcomes public before the lockbox began. Outside the final test: `final.py` does not import this.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from . import log, sidescreen
from .asof import AsOf
from .config import Config, DateSpan
from .events import check_window
from .timeutil import decision_time, hour_map, hours_of_day

REGISTRATION = Path("config/side_weather_w0.yaml")
FEATURES = "derived/side_w0_features.jsonl"
SCORES = "derived/side_w0_scores.json"
REPORT = Path("reports/side_w0.md")
SYSTEM_REGIONS = {
    "wind": ("COASTAL", "NORTH", "PANHANDLE", "SOUTH", "WEST"),
    "solar": ("CenterEast", "CenterWest", "FarEast", "FarWest", "NorthWest", "SouthEast"),
}
SOURCE = {"wind": "wind_region", "solar": "solar_region"}
MIN_ACTUAL_HOURS = 20


def load_registration(path: Path = REGISTRATION) -> tuple[dict[str, Any], str]:
    """The registration and the hash of its exact text."""
    text = path.read_text()
    return yaml.safe_load(text), hashlib.sha256(text.encode()).hexdigest()[:16]


def _by_hour(rows: Sequence[dict[str, Any]]) -> dict[tuple[str, dt.datetime], float]:
    return {(r["location"], r["valid_start"]): float(r["value"]) for r in rows if r["value"] is not None}


def _region(vals: dict[tuple[str, dt.datetime], float], kind: str, region: str, h: dt.datetime) -> float:
    """A region's value for an hour; `system` is the sum of every region (NaN if any is missing)."""
    if region != "system":
        return vals.get((region, h), math.nan)
    xs = [vals.get((r, h)) for r in SYSTEM_REGIONS[kind]]
    return math.nan if any(x is None for x in xs) else float(sum(x for x in xs if x is not None))


def day_features(
    cfg: Config,
    reg: dict[str, Any],
    day: dt.date,
    stood: dict[dt.date, dict[tuple[str, str, dt.datetime], float]],
) -> list[dict[str, Any]]:
    """W0 rows for every hour of `day`; records the forecasts standing at this decision in `stood`."""
    t = decision_time(day, cfg.decision.time, cfg.decision.lead_days)
    a = AsOf(cfg.data_dir, t, cfg.text_gaps)
    hours = hours_of_day(day)
    lo, hi = hours[0], hours[-1] + dt.timedelta(hours=1)
    fg, fe = reg["features"]["gap"], reg["features"]["recent_error"]
    row_vals: dict[dt.datetime, dict[str, float]] = defaultdict(dict)
    day_vals: dict[str, float] = {}
    stood[day] = {}
    for kind, spec in fg.items():
        cen = _by_hour(a.values(SOURCE[kind], series=spec["central"], valid_from=lo, valid_to=hi))
        cau = _by_hour(a.values(SOURCE[kind], series=spec["cautious"], valid_from=lo, valid_to=hi))
        for region in spec["regions"]:
            gaps = [cen.get((region, h), math.nan) - cau.get((region, h), math.nan) for h in hours]
            for h, g in zip(hours, gaps, strict=True):
                row_vals[h][f"w0_{kind}_gap_{region}"] = g
            ok = [g for g in gaps if not math.isnan(g)]
            day_vals[f"w0_{kind}_gap_{region}_day"] = sum(ok) / len(ok) if ok else math.nan
        for region in fe[kind]["regions"]:
            for h in hours:
                stood[day][(kind, region, h)] = _region(cen, kind, region, h)
    # Recent errors: actuals published before t against the forecast that stood at each day's decision.
    past = [day - dt.timedelta(days=k) for k in range(1, 9)]
    plo, phi = hours_of_day(past[-1])[0], hours_of_day(past[0])[-1] + dt.timedelta(hours=1)
    for kind, spec in fe.items():
        if kind not in SOURCE:
            continue
        act = _by_hour(a.values(SOURCE[kind], series="GEN", valid_from=plo, valid_to=phi))
        for region in spec["regions"]:
            errs: list[list[float]] = []
            for d in past:
                if d not in stood or len(errs) == fe["days"]:
                    continue
                e = [
                    _region(act, kind, region, h) - stood[d].get((kind, region, h), math.nan)
                    for h in hours_of_day(d)
                ]
                e = [x for x in e if not math.isnan(x)]
                if len(e) >= MIN_ACTUAL_HOURS:
                    errs.append(e)
            flat = [x for e in errs for x in e]
            day_vals[f"w0_{kind}_mae7_{region}"] = sum(abs(x) for x in flat) / len(flat) if flat else math.nan
            day_vals[f"w0_{kind}_bias7_{region}"] = sum(flat) / len(flat) if flat else math.nan
    out = []
    for he, flag, h in hour_map(day):
        out.append({"delivery_date": day.isoformat(), "he": he, "dst_flag": flag, **row_vals[h], **day_vals})
    return out


def build(
    cfg: Config,
    reg: dict[str, Any],
    start: dt.date,
    end: dt.date,
    out_file: str = FEATURES,
    *,
    after_final_test: bool = False,
) -> Path:
    """Write W0 features for start..end (a few days before `start` are built first to seed the errors)."""
    check_window(cfg, start - dt.timedelta(days=9), end, after_final_test=after_final_test)
    out = cfg.data_dir / out_file
    tmp = out.with_suffix(".tmp")
    stood: dict[dt.date, dict[tuple[str, str, dt.datetime], float]] = {}
    seed_start = max(cfg.study_start, start - dt.timedelta(days=9))
    n = 0
    with tmp.open("w") as f:
        for d in DateSpan(start=seed_start, end=end).days():
            rows = day_features(cfg, reg, d, stood)
            stood = {k: v for k, v in stood.items() if (d - k).days <= 9}
            if d >= start:
                for r in rows:
                    f.write(json.dumps(r) + "\n")
                    n += 1
    os.replace(tmp, out)
    log.info("w0_features_built", rows=n, first=str(start), last=str(end))
    return out


def load(path: Path) -> dict[tuple[dt.date, int, str], dict[str, float]]:
    """{(delivery_date, he, dst_flag): features}."""
    out = {}
    for line in path.read_text().splitlines():
        r = json.loads(line)
        k = (dt.date.fromisoformat(r.pop("delivery_date")), r.pop("he"), r.pop("dst_flag"))
        out[k] = {n: (math.nan if v is None else float(v)) for n, v in r.items()}
    return out


def run_screen(cfg: Config) -> dict[str, Any]:
    """Build the features and run the registered screen once (shared runner in `sidescreen`)."""
    reg, reg_hash = load_registration()
    s3 = cfg.stage3
    check_window(cfg, s3.first_feature_day, s3.evaluation_end)
    build(cfg, reg, s3.first_feature_day, s3.evaluation_end)
    return sidescreen.run(
        cfg,
        reg,
        reg_hash,
        "w0",
        load(cfg.data_dir / FEATURES),
        reg_path=REGISTRATION,
        title="Side project 2, W0: ERCOT's own forecast uncertainty",
        notes=[
            "ERCOT's actual generation (GEN) includes curtailment, so `recent error` mixes forecast misses "
            "with output that was cut back."
        ],
    )


def clean(cfg: Config, *, yes: bool) -> list[Path]:
    """Derived W0 files listed in the registration; deleted only with `yes`. Record files are kept."""
    return sidescreen.clean(cfg, load_registration()[0], yes=yes)
