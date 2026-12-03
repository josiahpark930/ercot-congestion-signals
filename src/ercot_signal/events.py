"""Side project 1: event study (registration in `config/side_events.yaml`).

For each path, the days after a grid event was published (before the decision time) are compared with
the other days of the same month, on three daily outcomes: mean DART, whether any hour moved by
$20 or more, and the market benchmark's pinball loss. The effect is month-stratified, with a circular
day-block bootstrap. The screen uses Bonferroni over every event x path x outcome. Combinations that
pass are confirmed once on new data (`confirm`), never on the lockbox or the final test's window.

Outside the final test: `final.py` does not import this module, so it is not in the stamp.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import random
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from . import ablation, log, metrics, selection, textfeat, trials, walkforward
from .config import Config
from .db import connect
from .targets import hourly_view

REGISTRATION = Path("config/side_events.yaml")
TRIAL_LOG = "side_trials.jsonl"
SCORES = "derived/side_event_screen.json"
REPORT = Path("reports/side_event_study.md")


def load_registration(path: Path = REGISTRATION) -> tuple[dict[str, Any], str]:
    """The registration and the hash of its exact text."""
    text = path.read_text()
    return yaml.safe_load(text), hashlib.sha256(text.encode()).hexdigest()[:16]


def check_window(cfg: Config, start: dt.date, end: dt.date, *, after_final_test: bool = False) -> None:
    """Refuse any window touching the lockbox or the final test's development window.

    `after_final_test` (only for runs that have checked the final test has concluded) lifts the
    development-window ban; the lockbox is always refused.
    """
    ft = cfg.final_test
    banned = [(cfg.lockbox.start, cfg.lockbox.end)]
    if not after_final_test:
        banned.append((ft.dev.test_start, ft.looks[-1].test_end))
    for a, b in banned:
        if start <= b and a <= end:
            raise ValueError(f"window {start}..{end} overlaps a protected window {a}..{b}")


def event_flags(
    rows: dict[tuple[str, dt.date], dict[str, Any]],
    reg: dict[str, Any],
    days: Sequence[dt.date],
) -> dict[str, dict[str, dict[dt.date, bool | None]]]:
    """{event: {path: {day: flag}}}; None where the inputs do not exist (e.g. no RUC study yet)."""
    out: dict[str, dict[str, dict[dt.date, bool | None]]] = {}
    for ev, spec in reg["events"].items():
        out[ev] = {}
        for p in reg["paths"]:
            vals: dict[dt.date, float | None] = {}
            for d in days:
                r = rows.get((p, d))
                xs = [r.get(f) for f in spec["features"]] if r else [None]
                ok = all(x is not None and not (isinstance(x, float) and math.isnan(x)) for x in xs)
                vals[d] = float(sum(xs)) if ok else None  # type: ignore[arg-type]
            if spec["rule"] == "top_decile":
                known = sorted(v for v in vals.values() if v is not None)
                cut = known[int(0.9 * len(known))] if known else math.inf
                out[ev][p] = {d: (None if v is None else v >= cut and v > 0) for d, v in vals.items()}
            elif spec["rule"] == "at_least_one":
                out[ev][p] = {d: (None if v is None else v >= 1) for d, v in vals.items()}
            else:
                raise ValueError(f"unknown rule {spec['rule']}")
    return out


def daily_outcomes(
    cfg: Config, paths: Sequence[str], start: dt.date, end: dt.date, known_before: dt.datetime, large: float
) -> dict[str, dict[dt.date, dict[str, float]]]:
    """{path: {day: {mean_dart, large_move, market_loss}}} from hours public before `known_before`.

    Days need every hour present (and a market benchmark for every hour) to count.
    """
    taus = cfg.benchmarks.quantiles
    specs = [p for p in selection.load_frozen(cfg) if p.name in paths]
    con = connect()
    hourly_view(con, cfg.data_dir, (cfg.lockbox.start, cfg.lockbox.end))
    tgt = walkforward._targets(con, cfg, specs, end)
    bench = walkforward._bench(con, cfg)
    out: dict[str, dict[dt.date, dict[str, float]]] = {}
    for p in paths:
        by_day: dict[dt.date, list[tuple[float, list[float] | None]]] = defaultdict(list)
        for h, (y, kn) in tgt.get(p, {}).items():
            d = _hour_day(h)
            if not (start <= d <= end) or kn >= known_before:
                continue
            by_day[d].append((float(y), ablation._market(bench, p, h, taus)))
        out[p] = {}
        for d, hs in by_day.items():
            if len(hs) < 23 or any(m is None for _, m in hs):
                continue
            ys = [y for y, _ in hs]
            loss = [
                sum(metrics.pinball(y, q, t) for q, t in zip(m, taus, strict=True)) / len(taus)
                for y, m in hs
                if m is not None
            ]
            out[p][d] = {
                "mean_dart": sum(ys) / len(ys),
                "large_move": float(max(abs(y) for y in ys) >= large),
                "market_loss": sum(loss) / len(loss),
            }
    return out


def _hour_day(h: dt.datetime) -> dt.date:
    """Delivery day of an hour starting at `h` (CPT calendar day of the hour's start)."""
    from .timeutil import CPT

    return h.astimezone(CPT).date()


def stratified_effect(days: Sequence[dt.date], flag: Sequence[bool], y: Sequence[float]) -> float:
    """Mean over event days of (outcome - mean outcome of same-month non-event days)."""
    base: dict[tuple[int, int], list[float]] = defaultdict(list)
    for d, f, v in zip(days, flag, y, strict=True):
        if not f:
            base[(d.year, d.month)].append(v)
    diffs = [
        v - sum(base[(d.year, d.month)]) / len(base[(d.year, d.month)])
        for d, f, v in zip(days, flag, y, strict=True)
        if f and base[(d.year, d.month)]
    ]
    return sum(diffs) / len(diffs) if diffs else math.nan


def bootstrap_effect(
    days: Sequence[dt.date], flag: Sequence[bool], y: Sequence[float], reps: int, block: int, seed: int
) -> list[float]:
    """Effect recomputed on circular day-block resamples (days in date order; flags travel with days)."""
    n = len(days)
    rng = random.Random(seed)
    out = []
    for _ in range(reps):
        idx: list[int] = []
        while len(idx) < n:
            s = rng.randrange(n)
            idx += [(s + k) % n for k in range(min(block, n - len(idx)))]
        e = stratified_effect([days[i] for i in idx], [flag[i] for i in idx], [y[i] for i in idx])
        if not math.isnan(e):
            out.append(e)
    return sorted(out)


def _ci(draws: Sequence[float], level: float) -> tuple[float, float]:
    if not draws:
        return math.nan, math.nan
    lo = draws[int((1 - level) / 2 * (len(draws) - 1))]
    hi = draws[int((1 + level) / 2 * (len(draws) - 1))]
    return lo, hi


def screen(
    reg: dict[str, Any],
    flags: dict[str, dict[str, dict[dt.date, bool | None]]],
    outcomes: dict[str, dict[dt.date, dict[str, float]]],
) -> list[dict[str, Any]]:
    """Every event x path x outcome with its effect, 95% CI and Bonferroni CI."""
    bs = reg["bootstrap"]
    n_tests = len(reg["events"]) * len(reg["paths"]) * len(reg["outcomes"])
    adj = 1 - reg["screen"]["alpha"] / n_tests
    res = []
    for ev in reg["events"]:
        for p in reg["paths"]:
            days = sorted(d for d, f in flags[ev][p].items() if f is not None and d in outcomes[p])
            fl = [bool(flags[ev][p][d]) for d in days]
            for oc in reg["outcomes"]:
                y = [outcomes[p][d][oc] for d in days]
                row: dict[str, Any] = {
                    "event": ev,
                    "path": p,
                    "outcome": oc,
                    "days": len(days),
                    "event_days": sum(fl),
                }
                if sum(fl) < reg["min_event_days"] or sum(fl) == len(fl):
                    row.update(status="too few events", effect=math.nan)
                    res.append(row)
                    continue
                draws = bootstrap_effect(days, fl, y, bs["reps"], bs["block_days"], bs["seed"])
                lo95, hi95 = _ci(draws, 0.95)
                lo, hi = _ci(draws, adj)
                row.update(
                    effect=stratified_effect(days, fl, y),
                    ci95=[lo95, hi95],
                    ci_adj=[lo, hi],
                    adj_level=adj,
                    passes=bool(lo > 0 or hi < 0),
                    status="tested",
                )
                res.append(row)
    return res


def run_screen(cfg: Config) -> list[dict[str, Any]]:
    """Run the registered screen once and write its report; the registration hash is logged with it."""
    reg, reg_hash = load_registration()
    w = reg["screen"]["window"]
    start, end = w["start"], w["end"]
    check_window(cfg, start, end)
    rows = textfeat.load(cfg.data_dir / reg["features_file"])
    days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
    flags = event_flags(rows, reg, days)
    outcomes = daily_outcomes(
        cfg, reg["paths"], start, end, cfg.lockbox.window().start, reg["large_move_usd"]
    )
    res = screen(reg, flags, outcomes)
    out = {"registration_hash": reg_hash, "registration": reg, "results": res}
    (cfg.data_dir / SCORES).write_text(json.dumps(out, indent=1, default=str))
    trial = trials.record(
        cfg.data_dir / TRIAL_LOG,
        "side_event_screen",
        {"registration_hash": reg_hash, "registration": json.loads(json.dumps(reg, default=str))},
        {"passing": [r for r in res if r.get("passes")]},
    )
    REPORT.write_text(report(reg, reg_hash, res, trial))
    log.info("event_screen_done", trial=trial, passing=sum(bool(r.get("passes")) for r in res))
    return res


def report(reg: dict[str, Any], reg_hash: str, res: Sequence[dict[str, Any]], trial: str) -> str:
    """Markdown report of the screen."""
    w = reg["screen"]["window"]
    n = len(res)
    passing = [r for r in res if r.get("passes")]
    unit = {"mean_dart": "$/MWh", "large_move": "share of days", "market_loss": "pinball"}
    L = [
        "# Side project 1: event study, screen",
        "",
        f"Window {w['start']} to {w['end']} (outcomes public before the lockbox began). Registration "
        f"`config/side_events.yaml` (hash `{reg_hash}`), written before this run. Trial `{trial}`.",
        "",
        "Effect: mean over event days of (outcome minus the same-month mean on non-event days). "
        f"Circular {reg['bootstrap']['block_days']}-day block bootstrap, {reg['bootstrap']['reps']} draws. "
        f"A combination passes the screen when its Bonferroni interval over all {n} tests excludes zero.",
        "",
        f"**{len(passing)} of {n} combinations pass the screen.**"
        + (
            " Those go to the confirmation run on new data (Mar-May 2027, from Jun 2, 2027)."
            if passing
            else ""
        ),
        "",
        "| event | path | outcome | days | event days | effect | 95% CI | Bonferroni CI | passes |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in res:
        if r["status"] != "tested":
            L.append(
                f"| {r['event']} | `{r['path']}` | {r['outcome']} | {r['days']} | {r['event_days']} |"
                " too few events | | | |"
            )
            continue
        L.append(
            f"| {r['event']} | `{r['path']}` | {r['outcome']} | {r['days']} | {r['event_days']} | "
            f"{r['effect']:+.3f} | [{r['ci95'][0]:+.3f}, {r['ci95'][1]:+.3f}] | "
            f"[{r['ci_adj'][0]:+.3f}, {r['ci_adj'][1]:+.3f}] | {'yes' if r['passes'] else 'no'} |"
        )
    L += ["", "Units: " + "; ".join(f"{k} in {v}" for k, v in unit.items()) + ".", ""]
    return "\n".join(L)
