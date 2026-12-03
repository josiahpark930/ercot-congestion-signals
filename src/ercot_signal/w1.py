"""Side project 2, step W1: GEFS ensemble mean and spread as features (`config/side_weather_w1.yaml`).

From each day's stored Texas boxes (`gefs.py`), zone averages per 3-hourly lead:
* wind: mean speed from the ensemble-mean U and V, and spread sqrt(sdU^2 + sdV^2);
* temperature (2 m, in C): mean and spread;
* solar: downward shortwave radiation and total cloud cover, mean and spread.
Each delivery hour takes the lead whose valid time is nearest its middle; day means are added too.
Judged by the shared side-screen runner (`sidescreen.py`), exactly as W0 was.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from . import gefs, log, sidescreen
from .config import Config
from .events import check_window
from .timeutil import hour_map

REGISTRATION = Path("config/side_weather_w1.yaml")
FEATURES = "derived/side_w1_features.jsonl"


def load_registration(path: Path = REGISTRATION) -> tuple[dict[str, Any], str]:
    """The registration and the hash of its exact text."""
    text = path.read_text()
    return yaml.safe_load(text), hashlib.sha256(text.encode()).hexdigest()[:16]


def zone_masks(reg: dict[str, Any]) -> dict[str, np.ndarray]:
    """Boolean grid mask of each registered zone within the stored box."""
    lats, lons = gefs.box_coords()
    la, lo = np.meshgrid(lats, lons, indexing="ij")
    out = {}
    for z, (a, b, c, d) in reg["zones"].items():
        m = (la >= a) & (la <= b) & (lo >= c) & (lo <= d)
        if not m.any():
            raise ValueError(f"zone {z} has no grid points")
        out[z] = m
    return out


def step_values(reg: dict[str, Any], day: dict[str, Any]) -> dict[int, dict[str, float]]:
    """{lead: {feature: value}} of zone averages for one stored day."""
    arr, masks, f = day["arrays"], zone_masks(reg), reg["features"]
    leads = sorted({int(k.split(":")[2]) for k in arr})
    out: dict[int, dict[str, float]] = {}
    for lead in leads:

        def g(file: str, name: str, lead: int = lead) -> np.ndarray:
            a: np.ndarray = arr[f"{file}:{name}:{lead}"]
            return a

        v: dict[str, float] = {}
        speed = np.hypot(g("geavg", "UGRD"), g("geavg", "VGRD"))
        wspread = np.hypot(g("gespr", "UGRD"), g("gespr", "VGRD"))
        for z in f["wind"]["zones"]:
            v[f"w1_wind_speed_{z}"] = float(speed[masks[z]].mean())
            v[f"w1_wind_spread_{z}"] = float(wspread[masks[z]].mean())
        for z in f["temperature"]["zones"]:
            v[f"w1_temp_{z}"] = float(g("geavg", "TMP")[masks[z]].mean() - 273.15)
            v[f"w1_temp_spread_{z}"] = float(g("gespr", "TMP")[masks[z]].mean())
        for z in f["solar"]["zones"]:
            v[f"w1_dswrf_{z}"] = float(g("geavg", "DSWRF")[masks[z]].mean())
            v[f"w1_dswrf_spread_{z}"] = float(g("gespr", "DSWRF")[masks[z]].mean())
            v[f"w1_cloud_{z}"] = float(g("geavg", "TCDC")[masks[z]].mean())
            v[f"w1_cloud_spread_{z}"] = float(g("gespr", "TCDC")[masks[z]].mean())
        out[lead] = v
    return out


def day_rows(reg: dict[str, Any], delivery: dt.date, day: dict[str, Any]) -> list[dict[str, Any]]:
    """W1 rows for every hour of `delivery` from its stored GEFS day."""
    meta = day["meta"]
    run0 = dt.datetime.combine(dt.date.fromisoformat(meta["run_day"]), dt.time(int(meta["run"])), dt.UTC)
    steps = step_values(reg, day)
    valid = {lead: run0 + dt.timedelta(hours=lead) for lead in steps}
    names = sorted(next(iter(steps.values())))
    means = {f"{n}_day": sum(s[n] for s in steps.values()) / len(steps) for n in names if "spread" in n}
    out = []
    for he, flag, h in hour_map(delivery):
        mid = h + dt.timedelta(minutes=30)
        lead = min(valid, key=lambda k: abs((valid[k] - mid).total_seconds()))
        out.append({"delivery_date": str(delivery), "he": he, "dst_flag": flag, **steps[lead], **means})
    return out


def build(
    cfg: Config,
    reg: dict[str, Any],
    start: dt.date,
    end: dt.date,
    out_file: str = FEATURES,
    *,
    after_final_test: bool = False,
) -> tuple[Path, int]:
    """Write W1 features for every stored day in start..end; returns the file and the days missing."""
    check_window(cfg, start, end, after_final_test=after_final_test)
    src = cfg.data_dir / gefs.OUT_DIR
    out = cfg.data_dir / out_file
    tmp = out.with_suffix(".tmp")
    missing = 0
    with tmp.open("w") as f:
        d = start
        while d <= end:
            p = src / f"{d}.npz"
            if p.exists():
                for r in day_rows(reg, d, gefs.load_day(p)):
                    f.write(json.dumps(r) + "\n")
            else:
                missing += 1
            d += dt.timedelta(days=1)
    os.replace(tmp, out)
    log.info("w1_features_built", first=str(start), last=str(end), missing_days=missing)
    return out, missing


def load(path: Path) -> dict[tuple[dt.date, int, str], dict[str, float]]:
    """{(delivery_date, he, dst_flag): features}."""
    out = {}
    for line in path.read_text().splitlines():
        r = json.loads(line)
        k = (dt.date.fromisoformat(r.pop("delivery_date")), r.pop("he"), r.pop("dst_flag"))
        out[k] = {n: (math.nan if v is None else float(v)) for n, v in r.items()}
    return out


def fetch(cfg: Config) -> dict[str, int]:
    """Download (resumably) every screen-window day's GEFS boxes."""
    reg, _ = load_registration()
    return gefs.fetch(cfg, reg, cfg.stage3.first_feature_day, cfg.stage3.evaluation_end)


def run_screen(cfg: Config) -> dict[str, Any]:
    """Build W1 features from the stored days and run the registered screen once."""
    reg, reg_hash = load_registration()
    s3 = cfg.stage3
    _, missing = build(cfg, reg, s3.first_feature_day, s3.evaluation_end)
    total = (s3.evaluation_end - s3.first_feature_day).days + 1
    if missing > 0.05 * total:
        raise RuntimeError(f"{missing} of {total} days have no GEFS data; run `ercot-signal w1-fetch` first")
    return sidescreen.run(
        cfg,
        reg,
        reg_hash,
        "w1",
        load(cfg.data_dir / FEATURES),
        reg_path=REGISTRATION,
        title="Side project 2, W1: NOAA GEFS ensemble mean and spread",
        notes=[
            f"{missing} of {total} delivery days had no GEFS run posted before the decision (or failed to "
            "download); their W1 features are missing.",
            "Wind is at 10 m, not hub height; the spread files have no 80-100 m wind.",
        ],
    )


def clean(cfg: Config, *, yes: bool) -> list[Path]:
    """W1's derived files and stored GEFS days; deleted only with `yes`. Record files are kept."""
    return sidescreen.clean(cfg, load_registration()[0], yes=yes)
