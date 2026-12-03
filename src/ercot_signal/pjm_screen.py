"""Side project 4: the registered PJM constraint-binding screen (`config/side_pjm_constraints.yaml`).

Reads the files `pjm.fetch` stored. One row per (constraint, EPT delivery day D) for the 20 monitored
facilities binding in real time on the most days of 2022. Every input is what was known at 09:30 EPT
on D-1 under the registered posting rules:
* RT day X: from 12:00 EPT on the first PJM business day after X (so D-1 and D-2 are never known);
* DA day X: from 14:00 EPT on X-1;
* a load forecast: from 30 minutes after it was made.
The model, baselines, scoring and gate are the ERCOT screen's (`constraints.fit_once`, `constraints.score`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from . import constraints, log, pjm, trials
from .config import Config
from .db import connect
from .events import TRIAL_LOG

EPT = ZoneInfo("America/New_York")
ROWS = "derived/side_pjm_rows.jsonl"
REPORT = Path("reports/side_pjm.md")
CONFIRM_ROWS = "derived/side_pjm_confirm_rows.jsonl"
CONFIRM_SCORES = "derived/side_pjm_confirm_scores.json"
CONFIRM_REPORT = Path("reports/side_pjm_confirm.md")
LOOKBACK = 60
MIN_KNOWN = 3


def load_registration(path: Path = pjm.REGISTRATION) -> tuple[dict[str, Any], str]:
    """The registration and the hash of its exact text."""
    text = path.read_text()
    return yaml.safe_load(text), hashlib.sha256(text.encode()).hexdigest()[:16]


# --- posting rules --------------------------------------------------------------------------------


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    d = dt.date(year, month, 1)
    d += dt.timedelta(days=(weekday - d.weekday()) % 7)
    return d + dt.timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
    d = (dt.date(year, month, 28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
    return d - dt.timedelta(days=(d.weekday() - weekday) % 7)


def nerc_holidays(year: int) -> set[dt.date]:
    """The six NERC holidays; one falling on a Sunday is observed on the Monday."""
    days = {
        dt.date(year, 1, 1),
        _last_weekday(year, 5, 0),  # Memorial Day
        dt.date(year, 7, 4),
        _nth_weekday(year, 9, 0, 1),  # Labor Day
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving
        dt.date(year, 12, 25),
    }
    return {d + dt.timedelta(days=1) if d.weekday() == 6 else d for d in days}


def business_day(d: dt.date) -> bool:
    """Monday-Friday except NERC holidays."""
    return d.weekday() < 5 and d not in nerc_holidays(d.year)


def _at(d: dt.date, hh: int, mm: int = 0) -> dt.datetime:
    return dt.datetime(d.year, d.month, d.day, hh, mm, tzinfo=EPT)


def decision(day: dt.date) -> dt.datetime:
    """09:30 EPT on the day before delivery."""
    return _at(day - dt.timedelta(days=1), 9, 30)


def rt_known_at(day: dt.date) -> dt.datetime:
    """12:00 EPT on the first business day after `day`."""
    x = day + dt.timedelta(days=1)
    while not business_day(x):
        x += dt.timedelta(days=1)
    return _at(x, 12)


def da_known_at(day: dt.date) -> dt.datetime:
    """14:00 EPT on the day before `day`."""
    return _at(day - dt.timedelta(days=1), 14)


LOAD_LAG = dt.timedelta(minutes=30)


# --- reading the stored feeds ---------------------------------------------------------------------


def _scan(cfg: Config, key: str) -> str | None:
    files = sorted((cfg.data_dir / pjm.OUT_DIR / key).glob("*.parquet"))
    if not files:
        return None
    return "read_parquet([" + ",".join(f"'{p}'" for p in files) + "])"


def _ts(col: str) -> str:
    """A Data Miner timestamp string as a TIMESTAMP (ISO, or the US style some exports use)."""
    return f"coalesce(TRY_CAST({col} AS TIMESTAMP), try_strptime({col}, '%m/%d/%Y %I:%M:%S %p'))"


def read_binding(cfg: Config, key: str, last: dt.date) -> dict[str, Any]:
    """{'bound': {(constraint, day): (hours bound, max |shadow|)}, 'days': EPT days with any row}."""
    src = _scan(cfg, key)
    if src is None:
        return {"bound": {}, "days": set()}
    con = connect()
    con.execute(
        f"""CREATE TEMP TABLE b AS SELECT DISTINCT monitored_facility AS c,
              {_ts("datetime_beginning_ept")} AS t, TRY_CAST(shadow_price AS DOUBLE) AS v FROM {src}"""
    )
    days = {
        r[0] for r in con.execute("SELECT DISTINCT CAST(t AS DATE) FROM b WHERE t IS NOT NULL").fetchall()
    }
    rows = con.execute(
        """SELECT c, CAST(t AS DATE) AS d, count(DISTINCT hour(t)), max(abs(v)) FROM b
           WHERE v IS NOT NULL AND v <> 0 AND c IS NOT NULL AND t IS NOT NULL GROUP BY 1, 2"""
    ).fetchall()
    return {
        "bound": {(c, d): (int(h), float(m)) for c, d, h, m in rows if d <= last},
        "days": {d for d in days if d <= last},
    }


def read_load(
    cfg: Config, reg: dict[str, Any]
) -> dict[str, dict[dt.date, list[tuple[dt.datetime, list[float]]]]]:
    """{area: {EPT day: [(known_at, hourly MW for that day), ...]}} per snapshot, oldest first."""
    src = _scan(cfg, "load")
    if src is None:
        return {}
    areas = reg["features"]["load"]["areas"]
    west = reg["features"]["load"]["west"]
    con = connect()
    con.execute(
        f"""CREATE TEMP TABLE f AS SELECT DISTINCT upper(trim(forecast_area)) AS a,
              {_ts("evaluated_at_utc")} AS e, {_ts("forecast_hour_beginning_ept")} AS h,
              TRY_CAST(forecast_load_mw AS DOUBLE) AS mw FROM {src}"""
    )
    plain = [a for a in areas if a != "WEST"]
    q = f"""SELECT a, e, h, mw FROM f WHERE a IN ({",".join("?" * len(plain))}) AND mw IS NOT NULL
            UNION ALL
            SELECT 'WEST', e, h, sum(mw) FROM f WHERE a IN ({",".join("?" * len(west))}) AND mw IS NOT NULL
            GROUP BY e, h HAVING count(DISTINCT a) = {len(west)}"""
    acc: dict[tuple[str, dt.datetime, dt.date], list[float]] = defaultdict(list)
    for a, e, h, mw in con.execute(q, [*plain, *west]).fetchall():
        if e is None or h is None:
            continue
        known = e.replace(tzinfo=dt.UTC) + LOAD_LAG
        acc[(a, known, h.date())].append(float(mw))
    out: dict[str, dict[dt.date, list[tuple[dt.datetime, list[float]]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for (a, known, d), v in sorted(acc.items(), key=lambda kv: kv[0][1]):
        out[a][d].append((known, v))
    return out


# --- rows -----------------------------------------------------------------------------------------


def known_days(data_days: set[dt.date], day: dt.date) -> list[dt.date]:
    """RT days known at `day`'s decision, newest first, searched back LOOKBACK days."""
    t = decision(day)
    back = (day - dt.timedelta(days=k) for k in range(1, LOOKBACK + 1))
    return [x for x in back if x in data_days and rt_known_at(x) <= t]


def load_features(
    load: dict[str, dict[dt.date, list[tuple[dt.datetime, list[float]]]]], areas: Sequence[str], day: dt.date
) -> dict[str, float]:
    """Day mean and max of the latest forecast for `day` known at its decision, per area."""
    t = decision(day)
    out = {}
    for a in areas:
        snaps = [v for known, v in load.get(a, {}).get(day, []) if known <= t]
        v = snaps[-1] if snaps else []
        out[f"load_{a.lower()}_mean"] = sum(v) / len(v) if v else math.nan
        out[f"load_{a.lower()}_max"] = max(v) if v else math.nan
    return out


def day_rows(
    names: Sequence[str],
    day: dt.date,
    rt: dict[str, Any],
    da: dict[str, Any],
    load_f: dict[str, float],
) -> list[dict[str, Any]]:
    """One row per constraint for delivery day `day` (no target)."""
    kd = known_days(rt["days"], day)
    d1 = day - dt.timedelta(days=1)
    da_ok = d1 in da["days"] and da_known_at(d1) <= decision(day)
    out = []
    for code, c in enumerate(names):

        def rate(k: int, c: str = c) -> float:
            ds = kd[:k]
            return sum((c, x) in rt["bound"] for x in ds) / len(ds) if len(ds) >= MIN_KNOWN else math.nan

        last = kd[0] if kd else None
        since = next((x for x in kd if (c, x) in rt["bound"]), None)
        out.append(
            {
                "constraint": c,
                "delivery_date": day.isoformat(),
                "constraint_code": float(code),
                "lag_last_known": float((day - last).days) if last else math.nan,
                "bound_last_known": float((c, last) in rt["bound"]) if last else math.nan,
                "hours_last_known": float(rt["bound"].get((c, last), (0, 0.0))[0]) if last else math.nan,
                "rate_7d": rate(7),
                "rate_30d": rate(30),
                "days_since_bound": float((day - since).days) if since else float(LOOKBACK),
                "max_abs_shadow_7d": max((rt["bound"].get((c, x), (0, 0.0))[1] for x in kd[:7]), default=0.0),
                "da_hours_bound_d1": float(da["bound"].get((c, d1), (0, 0.0))[0]) if da_ok else math.nan,
                "da_max_abs_shadow_d1": da["bound"].get((c, d1), (0, 0.0))[1] if da_ok else math.nan,
                "month": float(day.month),
                "dow": float(day.weekday()),
                **load_f,
            }
        )
    return out


def universe(reg: dict[str, Any], rt: dict[str, Any]) -> list[str]:
    """The registered top-N monitored facilities by RT binding days in the selection window."""
    w = reg["universe"]["select_window"]
    n: dict[str, int] = defaultdict(int)
    for c, d in rt["bound"]:
        if w["start"] <= d <= w["end"]:
            n[c] += 1
    return [c for c, _ in sorted(n.items(), key=lambda kv: (-kv[1], kv[0]))[: reg["universe"]["top_n"]]]


def build(
    cfg: Config,
    reg: dict[str, Any],
    start: dt.date,
    end: dt.date,
    *,
    names: Sequence[str] | None = None,
    rows_file: str = ROWS,
    last: dt.date | None = None,
) -> dict[str, Any]:
    """Write every scored (constraint, day) row with its target and the DA reference.

    The screen selects the universe from the data (`names=None`) and reads nothing after the screen's
    fetch window; the confirmation passes the screen's universe and its own `last` day.
    """
    last = last or reg["fetch"]["end"]
    rt, da = read_binding(cfg, "rt", last), read_binding(cfg, "da", last)
    load = read_load(cfg, reg)
    areas = reg["features"]["load"]["areas"]
    names = list(names) if names is not None else universe(reg, rt)
    gaps, da_missing, n = [], 0, 0
    out = cfg.data_dir / rows_file
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as f:
        d = start
        while d <= end:
            if d not in rt["days"]:
                gaps.append(d.isoformat())
            else:
                da_missing += d not in da["days"]
                for r in day_rows(names, d, rt, da, load_features(load, areas, d)):
                    r["y"] = float((r["constraint"], d) in rt["bound"])
                    r["dam_ref"] = float((r["constraint"], d) in da["bound"])
                    f.write(json.dumps(r) + "\n")
                    n += 1
            d += dt.timedelta(days=1)
    log.info("pjm_rows_built", rows=n, rt_gap_days=len(gaps), da_missing_days=da_missing)
    return {"universe": names, "rows_built": n, "rt_gap_days": gaps, "da_missing_days": da_missing}


# --- screen ---------------------------------------------------------------------------------------


def fold_months(reg: dict[str, Any]) -> list[dt.date]:
    """First days of the registered test months, 2023-01 to 2024-12."""
    first = dt.date(2023, 1, 1)
    last = reg["screen"]["rows"]["end"]
    out = []
    while first <= last:
        out.append(first)
        first = (first + dt.timedelta(days=32)).replace(day=1)
    return out


def train_rows(rows: Sequence[dict[str, Any]], first: dt.date) -> list[dict[str, Any]]:
    """Rows before `first` whose outcome was posted by `first`'s decision."""
    t = decision(first)
    return [r for r in rows if r["delivery_date"] < first and rt_known_at(r["delivery_date"]) <= t]


def predict(cfg: Config, reg: dict[str, Any], rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Monthly walk-forward: one model per test month, from `constraints.fit_once`."""
    preds = []
    for first in fold_months(reg):
        nxt = (first + dt.timedelta(days=32)).replace(day=1)
        tr = train_rows(rows, first)
        te = [r for r in rows if first <= r["delivery_date"] < nxt]
        if not tr or not te:
            continue
        for p in constraints.fit_once(cfg, tr, te):
            preds.append({**p, "fold": f"{first:%Y-%m}"})
        log.info("pjm_fold_done", month=f"{first:%Y-%m}", train=len(tr), test=len(te))
    return preds


def missing_files(cfg: Config, reg: dict[str, Any], *windows: dict[str, dt.date]) -> list[str]:
    """Stored month files that are absent, for the given fetch windows (default: the screen's)."""
    return [
        str(pjm.month_file(cfg, key, a, b).relative_to(cfg.data_dir))
        for f in windows or (reg["fetch"],)
        for key in pjm.FEEDS
        for a, b in pjm.months(f["start"], f["end"])
        if not pjm.month_file(cfg, key, a, b).exists()
    ]


def run_screen(cfg: Config) -> dict[str, Any]:
    """Build rows, walk forward once, score, log and report. Runs once."""
    reg, reg_hash = load_registration()
    out_path = cfg.data_dir / pjm.SCORES
    if out_path.exists():
        raise pjm.NotAllowed(f"the PJM screen has already run ({out_path}); it runs once")
    missing = missing_files(cfg, reg)
    if missing:
        raise pjm.NotAllowed(f"{len(missing)} month files are missing; run pjm-fetch first: {missing[:5]}")
    rw = reg["screen"]["rows"]
    built = build(cfg, reg, rw["start"], rw["end"])
    rows = constraints.load(cfg.data_dir / ROWS)
    preds = predict(cfg, reg, rows)
    s = constraints.score(cfg, reg, preds)
    s.update(registration_hash=reg_hash, **built)
    trial = trials.record(
        cfg.data_dir / TRIAL_LOG,
        "side_pjm_screen",
        {"registration_hash": reg_hash, "universe": built["universe"]},
        {"gate": s["gate"]},
    )
    out_path.write_text(json.dumps(s, indent=1, default=str))
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(report(reg_hash, s, trial))
    log.info("pjm_screen_done", trial=trial, gate=s["gate"])
    return s


# --- confirmation ---------------------------------------------------------------------------------


def run_confirm(cfg: Config) -> dict[str, Any]:
    """The registered 2025 confirmation: one model, trained once, scored once. Runs once.

    Requires the screen's pass. Universe: the screen's 20 constraints, in the screen's order (so the
    constraint codes match). Training rows: the screen's stored rows (2022-2024) whose outcome was posted
    by the decision for the first confirmation day. Test rows: every 2025 day, built from data through
    the confirmation's fetch end. No retraining; the gate is the screen's.
    """
    reg, reg_hash = load_registration()
    if not pjm.screen_passed(cfg):
        raise pjm.NotAllowed("the confirmation runs only after the screen passed")
    out_path = cfg.data_dir / CONFIRM_SCORES
    if out_path.exists():
        raise pjm.NotAllowed(f"the PJM confirmation has already run ({out_path}); it runs once")
    c = reg["confirm"]
    missing = missing_files(cfg, reg, reg["fetch"], c["fetch"])
    if missing:
        raise pjm.NotAllowed(
            f"{len(missing)} month files are missing; run pjm-fetch --confirm first: {missing[:5]}"
        )
    screen = json.loads((cfg.data_dir / pjm.SCORES).read_text())
    names = screen["universe"]
    first, end = c["window"]["start"], c["window"]["end"]
    train = [
        r
        for r in train_rows(constraints.load(cfg.data_dir / ROWS), first)
        if c["train"]["start"] <= r["delivery_date"] <= c["train"]["end"]
    ]
    built = build(cfg, reg, first, end, names=names, rows_file=CONFIRM_ROWS, last=c["fetch"]["end"])
    test = constraints.load(cfg.data_dir / CONFIRM_ROWS)
    preds = [{**p, "fold": "confirm"} for p in constraints.fit_once(cfg, train, test)]
    log.info("pjm_confirm_fit", train=len(train), test=len(test))
    s = constraints.score(cfg, reg, preds)
    s.update(registration_hash=reg_hash, train_rows=len(train), screen_trial_gate=screen["gate"], **built)
    trial = trials.record(
        cfg.data_dir / TRIAL_LOG,
        "side_pjm_confirm",
        {"registration_hash": reg_hash, "universe": names},
        {"gate": s["gate"]},
    )
    out_path.write_text(json.dumps(s, indent=1, default=str))
    CONFIRM_REPORT.parent.mkdir(parents=True, exist_ok=True)
    CONFIRM_REPORT.write_text(report(reg_hash, s, trial, confirm=True))
    log.info("pjm_confirm_done", trial=trial, gate=s["gate"])
    return s


def report(reg_hash: str, s: dict[str, Any], trial: str, *, confirm: bool = False) -> str:
    """Markdown report. Aggregates only; per-constraint names stay out (PJM data is for internal use)."""

    def ci(x: dict[str, Any]) -> str:
        return f"{x['skill']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]"

    m = s["model"]
    per = list(s["per_constraint"].values())
    defined = [v for v in per if not math.isnan(v["skill_vs_recent"])]
    beats = sum(v["skill_vs_recent"] > 0 for v in defined)
    never = len(per) - len(defined)
    L = [
        "# Side project 4: will a PJM constraint bind in real time tomorrow? "
        + ("Confirmation" if confirm else "Screen"),
        "",
        (
            f"One model trained once on {s.get('train_rows')} screen rows (2022-2024), scored on 2025 "
            "with the screen's 20 constraints; no retraining. "
            if confirm
            else "Monthly walk-forward over 2023-2024. "
        )
        + f"Registration `{pjm.REGISTRATION}` (hash `{reg_hash}`), "
        f"written before any PJM data was fetched. Trial `{trial}`. {s['rows']} constraint-days over "
        f"{s['days']} days; base rate {s['base_rate']:.1%}. RT gap days skipped: {len(s['rt_gap_days'])}; "
        f"days with no DA rows (reference counted as 0): {s['da_missing_days']}.",
        "",
        "**Gate (pooled Brier skill vs the recent 7-day rate, CI lower bound > 0): "
        f"{'PASS' if s['gate']['pass'] else 'FAIL'}** — skill {ci(m['vs_recent'])}.",
        "",
        "PJM posts real-time constraints once per business day, so the newest known day at the "
        "decision is D-3 or older and there is no D-1 information. A fail may come from that schedule "
        "rather than the idea.",
        "",
        "| forecast | Brier | PR-AUC | model skill vs it |",
        "|---|---|---|---|",
        f"| model | {m['brier']:.4f} | {m['pr_auc']:.3f} | |",
    ]
    for k, label in (
        ("recent", "recent 7-day rate (baseline)"),
        ("climatology", "climatology"),
        ("dam_ref", "DA result for D (reference: posted after the decision)"),
    ):
        L.append(f"| {label} | {s[k]['brier']:.4f} | {s[k]['pr_auc']:.3f} | {ci(m[f'vs_{k}'])} |")
    L += [
        "",
        f"Per constraint: the model beats the recent rate on {beats} of the {len(defined)} constraints "
        f"with a defined skill ({never} of {len(per)} never bound and the recent rate stayed 0) "
        f"(names kept in `data/{CONFIRM_SCORES if confirm else pjm.SCORES}`, not in this report).",
    ]
    return "\n".join(L) + "\n"
