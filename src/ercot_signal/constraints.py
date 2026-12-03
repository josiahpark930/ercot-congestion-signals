"""Side project 3: will a transmission constraint bind in real time tomorrow? (`config/side_constraints.yaml`)

One row per (constraint, delivery day D) for the 20 constraints binding most often in the selection window.
Inputs are read through `AsOf` at D's decision time:
* SCED binding history: D-1 so far, D-2, the last 7 and 30 fully known days, days since last bound,
  and the highest shadow price in the last 7 days;
* DAM results for D-1 (posted on D-2);
* the latest hourly RUC study;
* system forecasts for D (from the Stage 3 fundamentals rows);
* the calendar.
The target is whether SCED bound the constraint on D, counted only from intervals published before the
lockbox began. The DAM result for D, posted after the decision, is reported as a reference, never used
as an input. One pooled LightGBM classifier is walked forward monthly on May-Aug 2026 and judged against
the constraint's own recent binding rate.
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

import numpy as np
import yaml

from . import features, gridfeat, log, metrics, models, sidescreen, trials, walkforward
from .asof import AsOf
from .config import Config, DateSpan, Span
from .db import connect
from .events import TRIAL_LOG, check_window
from .timeutil import CPT, decision_time, hours_of_day

REGISTRATION = Path("config/side_constraints.yaml")
ROWS = "derived/side_constraints_rows.jsonl"
SCORES = "derived/side_constraints_scores.json"
REPORT = Path("reports/side_constraints.md")
SYSTEM = (
    "wind_west",
    "wind_pan",
    "wind_south",
    "wind_coastal",
    "solar_sys",
    "solar_farwest",
    "load_sys",
    "netload_sys",
)
DAY = "CAST(timezone('America/Chicago', valid_start) AS DATE)"
NOT_FEATURES = {"constraint", "delivery_date", "y", "dam_ref"}


def load_registration(path: Path = REGISTRATION) -> tuple[dict[str, Any], str]:
    """The registration and the hash of its exact text."""
    text = path.read_text()
    return yaml.safe_load(text), hashlib.sha256(text.encode()).hexdigest()[:16]


def name_of(location: str) -> str:
    """Constraint name (all contingencies together)."""
    return location.split("|")[0]


def _scan(cfg: Config, source: str) -> str:
    files = sorted((cfg.data_dir / f"vintage/source={source}").glob("month=*/*.parquet"))
    return "read_parquet([" + ",".join(f"'{p}'" for p in files) + "], union_by_name=true)"


def universe(cfg: Config, reg: dict[str, Any]) -> list[str]:
    """The registered top-N constraints by SCED binding days in the selection window."""
    w = reg["universe"]["select_window"]
    lo, hi = hours_of_day(w["start"])[0], hours_of_day(w["end"])[-1] + dt.timedelta(hours=1)
    con = connect()
    rows = con.execute(
        f"""SELECT split_part(location, '|', 1) AS c, count(DISTINCT {DAY}) n
            FROM {_scan(cfg, "sced_shadow")} WHERE series = 'shadow_price' AND value > 0
              AND valid_start >= ? AND valid_start < ? AND published_at < ?
            GROUP BY 1 ORDER BY n DESC, c LIMIT ?""",
        [lo, hi, hi + dt.timedelta(days=1), reg["universe"]["top_n"]],
    ).fetchall()
    return [r[0] for r in rows]


def outcomes(
    cfg: Config, names: Sequence[str], start: dt.date, end: dt.date, cutoff: dt.datetime | None = None
) -> dict[str, set[dt.date]]:
    """{'sced'|'dam': {(constraint, day)}} bound on each day, from rows published before the lockbox."""
    cutoff = cutoff or cfg.lockbox.window().start
    lo, hi = hours_of_day(start)[0], hours_of_day(end)[-1] + dt.timedelta(hours=1)
    con = connect()
    out: dict[str, Any] = {}
    for key, src in (("sced", "sced_shadow"), ("dam", "dam_shadow")):
        q = con.execute(
            f"""SELECT DISTINCT split_part(location, '|', 1), {DAY}
                FROM {_scan(cfg, src)} WHERE series = 'shadow_price' AND value > 0
                  AND valid_start >= ? AND valid_start < ? AND published_at < ?
                  AND split_part(location, '|', 1) IN ({",".join("?" * len(names))})""",
            [lo, hi, cutoff, *names],
        ).fetchall()
        out[key] = {(c, d) for c, d in q}
    return out


def _system(rows: Sequence[dict[str, Any]]) -> dict[dt.date, dict[str, float]]:
    """Day mean and max of the system forecasts, from the HB_NORTH fundamentals rows."""
    acc: dict[dt.date, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if r["key"] == "HB_NORTH":
            for n in SYSTEM:
                v = r.get(n)
                if v is not None and not (isinstance(v, float) and math.isnan(v)):
                    acc[r["delivery_date"]][n].append(float(v))
    out = {}
    for d, vs in acc.items():
        f: dict[str, float] = {}
        for n in SYSTEM:
            x = vs.get(n, [])
            f[f"sys_{n}_mean"] = sum(x) / len(x) if x else math.nan
            f[f"sys_{n}_max"] = max(x) if x else math.nan
        out[d] = f
    return out


def day_rows(
    cfg: Config,
    names: Sequence[str],
    day: dt.date,
    system: dict[str, float],
    blackout: Span | None = None,
) -> list[dict[str, Any]]:
    """One row per constraint for delivery day `day`, from what was public before its decision.

    `blackout` hides everything published inside it (the live forecast hides the lockbox this way).
    """
    t = decision_time(day, cfg.decision.time, cfg.decision.lead_days)
    a = AsOf(cfg.data_dir, t, cfg.text_gaps, blackout)
    d1, d2 = day - dt.timedelta(days=1), day - dt.timedelta(days=2)
    sced = a.values("sced_shadow", series="shadow_price", valid_from=t - dt.timedelta(days=32), valid_to=t)
    bound: dict[str, dict[dt.date, set[dt.datetime]]] = defaultdict(lambda: defaultdict(set))
    shadow: dict[str, dict[dt.date, float]] = defaultdict(lambda: defaultdict(float))
    intervals: dict[dt.date, set[dt.datetime]] = defaultdict(set)
    for r in sced:
        d = r["valid_start"].astimezone(CPT).date()
        intervals[d].add(r["valid_start"])
        c = name_of(r["location"])
        if r["value"] and r["value"] > 0 and c in names:
            bound[c][d].add(r["valid_start"])
            shadow[c][d] = max(shadow[c][d], float(r["value"]))
    h1 = hours_of_day(d1)
    dam = a.values(
        "dam_shadow", series="shadow_price", valid_from=h1[0], valid_to=h1[-1] + dt.timedelta(hours=1)
    )
    dam_h: dict[str, set[dt.datetime]] = defaultdict(set)
    dam_max: dict[str, float] = defaultdict(float)
    for r in dam:
        c = name_of(r["location"])
        if r["value"] and r["value"] > 0:
            dam_h[c].add(r["valid_start"])
            dam_max[c] = max(dam_max[c], float(r["value"]))
    ruc_rows = gridfeat._latest_run(
        a.values(
            "ruc_constraints_hourly",
            series="violated_mw",
            valid_from=t - dt.timedelta(days=1),
            valid_to=t + dt.timedelta(days=1),
        )
    )
    ruc_h: dict[str, set[dt.datetime]] = defaultdict(set)
    for r in ruc_rows:
        ruc_h[name_of(r["location"])].add(r["valid_start"])
    known = [d2 - dt.timedelta(days=k) for k in range(30)]  # fully known days D-2 back to D-31
    have = [d for d in known if intervals.get(d)]
    out = []
    for code, c in enumerate(names):
        b = bound.get(c, {})

        def rate(days: Sequence[dt.date], b: dict[dt.date, set[dt.datetime]] = b) -> float:
            ds = [d for d in days if d in have]
            return sum(bool(b.get(d)) for d in ds) / len(ds) if len(ds) >= 3 else math.nan

        last = [k for k in range(1, 32) if b.get(day - dt.timedelta(days=k))]
        n1 = len(intervals.get(d1, ()))
        out.append(
            {
                "constraint": c,
                "delivery_date": day.isoformat(),
                "constraint_code": float(code),
                "share_d1_so_far": len(b.get(d1, ())) / n1 if n1 else math.nan,
                "bound_d2": float(bool(b.get(d2))) if d2 in have else math.nan,
                "share_d2": len(b.get(d2, ())) / len(intervals[d2]) if d2 in have else math.nan,
                "rate_7d": rate(known[:7]),
                "rate_30d": rate(known),
                "days_since_bound": float(last[0]) if last else 32.0,
                "max_shadow_7d": max(
                    (shadow[c].get(day - dt.timedelta(days=k), 0.0) for k in range(1, 9)), default=0.0
                ),
                "dam_hours_bound_d1": float(len(dam_h.get(c, ()))) if dam else math.nan,
                "dam_max_shadow_d1": dam_max.get(c, 0.0) if dam else math.nan,
                "ruc_hours_latest": float(len(ruc_h.get(c, ()))) if ruc_rows else math.nan,
                "month": float(day.month),
                "dow": float(day.weekday()),
                **system,
            }
        )
    return out


def build(
    cfg: Config,
    reg: dict[str, Any],
    names: Sequence[str],
    start: dt.date,
    end: dt.date,
    *,
    rows_file: str = ROWS,
    fund_file: str = features.FEATURES_FILE,
    cutoff: dt.datetime | None = None,
    after_final_test: bool = False,
) -> Path:
    """Write every (constraint, day) row with its target and the DAM reference.

    Outcomes count only if published before `cutoff` (default: the start of the lockbox).
    """
    check_window(cfg, start, end, after_final_test=after_final_test)
    fund = features.load(cfg.data_dir / fund_file)
    system = _system(fund)
    oc = outcomes(cfg, names, start, end, cutoff)
    out = cfg.data_dir / rows_file
    nan_sys = {f"sys_{n}_{s}": math.nan for n in SYSTEM for s in ("mean", "max")}
    with out.open("w") as f:
        for d in DateSpan(start=start, end=end).days():
            for r in day_rows(cfg, names, d, system.get(d, nan_sys)):
                r["y"] = float((r["constraint"], d) in oc["sced"])
                r["dam_ref"] = float((r["constraint"], d) in oc["dam"])
                f.write(json.dumps(r) + "\n")
    log.info("constraint_rows_built", first=str(start), last=str(end), constraints=len(names))
    return out


def load(path: Path) -> list[dict[str, Any]]:
    """The rows, with dates parsed and NaN restored."""
    rows = []
    for line in path.read_text().splitlines():
        r = json.loads(line)
        r["delivery_date"] = dt.date.fromisoformat(r["delivery_date"])
        rows.append({k: (math.nan if v is None else v) for k, v in r.items()})
    return rows


def predict_folds(
    cfg: Config, rows: Sequence[dict[str, Any]], last_test_day: dt.date
) -> list[dict[str, Any]]:
    """Walk forward monthly; each test row gets the model, recent-rate and climatology probabilities."""
    names = sorted(k for k in rows[0] if k not in NOT_FEATURES)
    params = cfg.stage3.lgbm.model_dump()
    preds = []
    for fold in walkforward.folds(cfg):
        tr = [r for r in rows if r["delivery_date"] <= fold.train_end]
        te = [r for r in rows if fold.start <= r["delivery_date"] <= min(fold.end, last_test_day)]
        if not tr or not te:
            continue
        X = np.array([[float(r[n]) for n in names] for r in tr])
        m = models.LgbmBinary(params, cfg.stage3.seed, names).fit(X, np.array([r["y"] for r in tr]))
        p = m.predict(np.array([[float(r[n]) for n in names] for r in te]))
        clim: dict[str, list[float]] = defaultdict(list)
        for r in tr:
            clim[r["constraint"]].append(r["y"])
        for r, pi in zip(te, p, strict=True):
            cr = clim.get(r["constraint"], [])
            preds.append(
                {
                    "constraint": r["constraint"],
                    "delivery_date": r["delivery_date"],
                    "fold": fold.month,
                    "y": r["y"],
                    "model": float(pi),
                    "recent": r["rate_7d"],
                    "climatology": sum(cr) / len(cr) if cr else math.nan,
                    "dam_ref": r["dam_ref"],
                }
            )
        log.info("constraint_fold_done", month=fold.month)
    return preds


def score(cfg: Config, reg: dict[str, Any], preds: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Pooled and per-constraint Brier, skill vs the recent rate and climatology, PR-AUC, and the gate."""
    bs = reg["screen"]["bootstrap"]
    ps = [p for p in preds if not math.isnan(p["recent"]) and not math.isnan(p["climatology"])]
    ms = ("model", "recent", "climatology", "dam_ref")

    def brier_by_day(m: str) -> list[float]:
        acc: dict[dt.date, float] = defaultdict(float)
        for p in ps:
            acc[p["delivery_date"]] += (p[m] - p["y"]) ** 2
        return [acc[d] for d in sorted(acc)]

    days = {m: brier_by_day(m) for m in ms}
    ys = [p["y"] for p in ps]
    out: dict[str, Any] = {"rows": len(ps), "days": len(days["model"]), "base_rate": sum(ys) / len(ys)}
    for m in ms:
        out[m] = {
            "brier": metrics.brier(ys, [p[m] for p in ps]),
            "pr_auc": metrics.average_precision(ys, [p[m] for p in ps]),
        }
    for ref in ("recent", "climatology", "dam_ref"):
        pt, a, b = metrics.block_bootstrap_skill(
            days["model"], days[ref], bs["reps"], bs["block_days"], bs["seed"], bs["ci"]
        )
        out["model"][f"vs_{ref}"] = {"skill": pt, "ci": [a, b]}
    per = {}
    for c in sorted({p["constraint"] for p in ps}):
        cp = [p for p in ps if p["constraint"] == c]
        cy = [p["y"] for p in cp]
        bm, br = metrics.brier(cy, [p["model"] for p in cp]), metrics.brier(cy, [p["recent"] for p in cp])
        per[c] = {
            "days": len(cp),
            "bound_days": int(sum(cy)),
            "skill_vs_recent": metrics.skill(bm, br),
            "pr_auc_model": metrics.average_precision(cy, [p["model"] for p in cp]),
        }
    out["per_constraint"] = per
    out["gate"] = {"pass": bool(out["model"]["vs_recent"]["ci"][0] > 0), **out["model"]["vs_recent"]}
    return out


def run_screen(cfg: Config) -> dict[str, Any]:
    """Build rows, walk forward once, score, log and report."""
    reg, reg_hash = load_registration()
    s3 = cfg.stage3
    last = s3.evaluation_end - dt.timedelta(days=1)  # Aug 31's last intervals post after the lockbox began
    check_window(cfg, s3.first_feature_day, last)
    names = universe(cfg, reg)
    build(cfg, reg, names, s3.first_feature_day, last)
    preds = predict_folds(cfg, load(cfg.data_dir / ROWS), last)
    s = score(cfg, reg, preds)
    s.update(registration_hash=reg_hash, universe=names)
    (cfg.data_dir / SCORES).write_text(json.dumps(s, indent=1, default=str))
    trial = trials.record(
        cfg.data_dir / TRIAL_LOG,
        "side_constraints_screen",
        {"registration_hash": reg_hash, "universe": names},
        {"gate": s["gate"]},
    )
    REPORT.write_text(report(cfg, reg_hash, s, trial))
    log.info("constraints_screen_done", trial=trial, gate=s["gate"])
    return s


def report(
    cfg: Config,
    reg_hash: str,
    s: dict[str, Any],
    trial: str,
    title: str = "Screen",
    design: str | None = None,
) -> str:
    """Markdown report of the constraint screen (or, with `title` and `design`, the confirmation)."""

    def ci(x: dict[str, Any]) -> str:
        return f"{x['skill']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]"

    m = s["model"]
    L = [
        f"# Side project 3: will a constraint bind in real time tomorrow? {title}",
        "",
        (
            design
            or f"Walk-forward months {', '.join(cfg.stage3.test_months)} (test days to Aug 30; outcomes "
            "published before the lockbox began)."
        )
        + f" Registration `{REGISTRATION}` (hash `{reg_hash}`), written before "
        f"this run. Trial `{trial}`. {s['rows']} constraint-days over {s['days']} days; "
        f"base rate {s['base_rate']:.1%}.",
        "",
        "**Gate (pooled Brier skill vs the recent 7-day rate, CI lower bound > 0): "
        f"{'PASS' if s['gate']['pass'] else 'FAIL'}** — skill {ci(m['vs_recent'])}.",
        "",
        "| forecast | Brier | PR-AUC | model's Brier skill vs it |",
        "|---|---|---|---|",
        f"| model (09:40 D-1) | {m['brier']:.4f} | {m['pr_auc']:.3f} | |",
        *[
            f"| {label} | {s[k]['brier']:.4f} | {s[k]['pr_auc']:.3f} | {ci(m[f'vs_{k}'])} |"
            for k, label in (
                ("recent", "recent 7-day rate"),
                ("climatology", "climatology"),
                ("dam_ref", "DAM result for D (reference: posted ~12:30 D-1, after the decision)"),
            )
        ],
        "",
        "## Per constraint (model vs its recent rate)",
        "",
        "| constraint | days | days bound | Brier skill vs recent | model PR-AUC |",
        "|---|---|---|---|---|",
    ]
    for c, v in sorted(s["per_constraint"].items(), key=lambda kv: -kv[1]["bound_days"]):
        L.append(
            f"| `{c}` | {v['days']} | {v['bound_days']} | {v['skill_vs_recent']:+.3f} |"
            f" {v['pr_auc_model']:.3f} |"
        )
    return "\n".join(L) + "\n"


CONFIRM_TRAIN = "derived/side_constraints_confirm_train.jsonl"
CONFIRM_TEST = "derived/side_constraints_confirm_test.jsonl"
CONFIRM_FUND = "derived/side_constraints_confirm_fund.jsonl"
CONFIRM_SCORES = "derived/side_constraints_confirm_scores.json"
CONFIRM_REPORT = Path("reports/side_constraints_confirm.md")


def run_confirm(cfg: Config, today: dt.date | None = None, now: dt.datetime | None = None) -> dict[str, Any]:
    """The registered confirmation: one model trained once on the screen window, tested on Mar-May 2027."""
    from . import weather_confirm  # final_test_concluded lives there

    reg, reg_hash = load_registration()
    c = reg["confirm"]
    today = today or dt.datetime.now(CPT).date()
    if today < c["earliest_run"]:
        raise weather_confirm.NotYet(f"the constraint confirmation may not run before {c['earliest_run']}")
    if c["requires_final_test_concluded"] and not weather_confirm.final_test_concluded(cfg):
        raise weather_confirm.NotYet(
            "the final test has not concluded; its development window must stay untouched"
        )
    out_path = cfg.data_dir / CONFIRM_SCORES
    if out_path.exists() and json.loads(out_path.read_text())["registration_hash"] != reg_hash:
        raise weather_confirm.NotYet("the confirmation already ran under a different registration")
    now = now or dt.datetime.now(dt.UTC)
    names = universe(cfg, reg)
    tr, te = c["train"], c["window"]
    build(cfg, reg, names, tr["start"], tr["end"], rows_file=CONFIRM_TRAIN)
    from .targets import build_hourly

    build_hourly(cfg.data_dir, cfg.study_start, today)
    hub = [features.Key("HB_NORTH", "HB_NORTH")]
    features.build(
        cfg,
        hub,
        days=DateSpan(start=te["start"], end=te["end"]).days(),
        exclude=cfg.lockbox,
        out_file=CONFIRM_FUND,
    )
    build(
        cfg,
        reg,
        names,
        te["start"],
        te["end"],
        rows_file=CONFIRM_TEST,
        fund_file=CONFIRM_FUND,
        cutoff=now,
        after_final_test=True,
    )
    train, test = load(cfg.data_dir / CONFIRM_TRAIN), load(cfg.data_dir / CONFIRM_TEST)
    preds = fit_once(cfg, train, test)
    s = score(cfg, reg, preds)
    s.update(registration_hash=reg_hash, universe=names, outcomes_published_before=now.isoformat())
    out_path.write_text(json.dumps(s, indent=1, default=str))
    trial = trials.record(
        cfg.data_dir / TRIAL_LOG,
        "side_constraints_confirm",
        {"registration_hash": reg_hash, "universe": names},
        {"gate": s["gate"]},
    )
    md = report(
        cfg,
        reg_hash,
        s,
        trial,
        "Confirmation",
        f"One model trained once on {tr['start']} to {tr['end']} (outcomes published before the lockbox "
        f"began), tested with no retraining on {te['start']} to {te['end']} (outcomes as published at "
        f"{now:%Y-%m-%d %H:%M} UTC).",
    )
    CONFIRM_REPORT.write_text(md)
    log.info("constraints_confirm_done", trial=trial, gate=s["gate"])
    return s


def fit_once(
    cfg: Config, train: Sequence[dict[str, Any]], test: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """One model on `train`, predictions for every `test` row (no retraining)."""
    names = sorted(k for k in train[0] if k not in NOT_FEATURES)
    X = np.array([[float(r[n]) for n in names] for r in train])
    m = models.LgbmBinary(cfg.stage3.lgbm.model_dump(), cfg.stage3.seed, names).fit(
        X, np.array([r["y"] for r in train])
    )
    p = m.predict(np.array([[float(r[n]) for n in names] for r in test]))
    clim: dict[str, list[float]] = defaultdict(list)
    for r in train:
        clim[r["constraint"]].append(r["y"])
    return [
        {
            "constraint": r["constraint"],
            "delivery_date": r["delivery_date"],
            "fold": "confirm",
            "y": r["y"],
            "model": float(pi),
            "recent": r["rate_7d"],
            "climatology": sum(clim[r["constraint"]]) / len(clim[r["constraint"]])
            if clim[r["constraint"]]
            else math.nan,
            "dam_ref": r["dam_ref"],
        }
        for r, pi in zip(test, p, strict=True)
    ]


def clean(cfg: Config, *, yes: bool) -> list[Path]:
    """Derived files listed in the registration; deleted only with `yes`."""
    return sidescreen.clean(cfg, load_registration()[0], yes=yes)


LIVE_FUND = "derived/briefing_constraint_fund.jsonl"


def live(cfg: Config, delivery: dt.date) -> dict[str, Any]:
    """Tomorrow's binding probabilities from the frozen confirmation model (shown, never scored here).

    The model is the registered confirmation model: trained once on the confirmation's training rows
    (outcomes published before the lockbox began), never retrained. Inputs are read as of the decision
    time with the lockbox's publications hidden, so no lockbox outcome reaches the forecast.
    """
    if cfg.lockbox.start <= delivery <= cfg.lockbox.end:
        raise ValueError("no forecasts for lockbox days")
    reg, reg_hash = load_registration()
    tr = reg["confirm"]["train"]
    names = universe(cfg, reg)
    train_path = cfg.data_dir / CONFIRM_TRAIN
    if not train_path.exists():
        build(cfg, reg, names, tr["start"], tr["end"], rows_file=CONFIRM_TRAIN)
    hub = [features.Key("HB_NORTH", "HB_NORTH")]
    features.build(cfg, hub, days=[delivery], exclude=cfg.lockbox, out_file=LIVE_FUND)
    nan_sys = {f"sys_{n}_{s}": math.nan for n in SYSTEM for s in ("mean", "max")}
    system = _system(features.load(cfg.data_dir / LIVE_FUND)).get(delivery, nan_sys)
    rows = day_rows(cfg, names, delivery, system, cfg.lockbox.window())
    for r in rows:
        r["delivery_date"] = delivery
        r["y"] = r["dam_ref"] = math.nan
    preds = fit_once(cfg, load(train_path), rows)
    return {
        "registration_hash": reg_hash,
        "trained_on": f"{tr['start']} to {tr['end']}",
        "rows": [
            {
                "constraint": p["constraint"],
                "model": p["model"],
                "recent": p["recent"],
                "days_since_bound": r["days_since_bound"],
            }
            for p, r in zip(preds, rows, strict=True)
        ],
    }
