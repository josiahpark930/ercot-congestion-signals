"""Side project 2, confirmation: the combined weather layer (W0 + W1), one pooled test on new data.

Registration `config/side_weather_confirm.yaml`. One market-anchored model per variant, trained once on
Dec 7, 2025 - Aug 31, 2026 (targets public before the lockbox), tested on Mar 1 - May 31, 2027 with no
retraining. The only pass/fail: pooled pinball skill over the four core paths, with a placebo.

Refuses to run before its date or before the final test has concluded, because March's price lags and
benchmarks reach into the final test's development window. The lockbox stays out of every price read.
Outside the final test's stamp: `final.py` does not import this module.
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

from . import (
    ablation,
    features,
    final,
    gefs,
    log,
    metrics,
    models,
    selection,
    sidescreen,
    trials,
    w0,
    w1,
    walkforward,
)
from .config import Config, DateSpan
from .db import connect
from .events import TRIAL_LOG
from .targets import build_hourly, hourly_view
from .timeutil import CPT

REGISTRATION = Path("config/side_weather_confirm.yaml")
FUND = "derived/side_confirm_features.jsonl"
W0_FILE = "derived/side_confirm_w0.jsonl"
W1_FILE = "derived/side_confirm_w1.jsonl"
SCORES = "derived/side_confirm_scores.json"
REPORT = Path("reports/side_weather_confirm.md")
TAG = "weather"


class NotYet(RuntimeError):
    """The registered conditions for running are not met."""


def load_registration(path: Path = REGISTRATION) -> tuple[dict[str, Any], str]:
    """The registration and the hash of its exact text."""
    text = path.read_text()
    return yaml.safe_load(text), hashlib.sha256(text.encode()).hexdigest()[:16]


def final_test_concluded(cfg: Config) -> bool:
    """The final look has run, or the interim look passed (so the final look never will)."""
    if final.scores_path(cfg, "final").exists():
        return True
    p = final.scores_path(cfg, "interim")
    return p.exists() and bool(json.loads(p.read_text())["g1_prime"]["pass"])


def check_ready(cfg: Config, reg: dict[str, Any], today: dt.date) -> None:
    """Refuse before the registered date or before the final test has concluded."""
    if today < reg["earliest_run"]:
        raise NotYet(f"the weather confirmation may not run before {reg['earliest_run']} (today is {today})")
    if reg["requires_final_test_concluded"] and not final_test_concluded(cfg):
        raise NotYet("the final test has not concluded; its development window must stay untouched")


def pooled(cfg: Config, preds: Sequence[dict[str, Any]], variant: str) -> dict[str, Any]:
    """Pooled skill vs fundamentals: daily losses summed over the core paths, day-block bootstrap."""
    taus, bs = cfg.benchmarks.quantiles, cfg.stage5.bootstrap
    core = set(cfg.stage5.g1.core_paths)
    ps = [p for p in preds if p["key"] in core]
    day_m: dict[dt.date, float] = defaultdict(float)
    day_f: dict[dt.date, float] = defaultdict(float)
    for p, lm, lf in zip(
        ps,
        ablation._hour_losses(ps, variant, taus),
        ablation._hour_losses(ps, "fundamentals", taus),
        strict=True,
    ):
        day_m[p["delivery_date"]] += lm
        day_f[p["delivery_date"]] += lf
    days = sorted(day_m)
    pt, a, b = metrics.block_bootstrap_skill(
        [day_m[d] for d in days], [day_f[d] for d in days], bs.reps, bs.block_days, bs.seed, bs.ci
    )
    return {"skill": pt, "ci": [a, b], "days": len(days), "paths": sorted({p["key"] for p in ps})}


def gate(cfg: Config, preds: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """The registered pass/fail."""
    plus, plac = pooled(cfg, preds, f"plus_{TAG}"), pooled(cfg, preds, f"placebo_{TAG}")
    ok = bool(plus["ci"][0] > 0 and plac["ci"][0] <= 0)
    return {"pooled_plus": plus, "pooled_placebo": plac, "pass": ok}


def _side(cfg: Config) -> dict[tuple[dt.date, int, str], dict[str, float]]:
    """W0 and W1 features merged per (date, he, dst_flag)."""
    out: dict[tuple[dt.date, int, str], dict[str, float]] = defaultdict(dict)
    for f, loader in ((W0_FILE, w0.load), (W1_FILE, w1.load)):
        for k, v in loader(cfg.data_dir / f).items():
            out[k].update(v)
    return dict(out)


def build_inputs(cfg: Config, reg: dict[str, Any], today: dt.date) -> None:
    """Weather downloads and every feature file, for the training and test windows only."""
    tr, te = reg["train"], reg["test"]
    w0reg, _ = w0.load_registration()
    w1reg, _ = w1.load_registration()
    gefs.fetch(cfg, w1reg, tr["start"], tr["end"])
    gefs.fetch(cfg, w1reg, te["start"], te["end"], after_final_test=True)
    for f in (W0_FILE, W1_FILE):
        (cfg.data_dir / f).unlink(missing_ok=True)
    parts: list[str] = []
    for i, (a, b) in enumerate(((tr["start"], tr["end"]), (te["start"], te["end"]))):
        p0 = w0.build(cfg, w0reg, a, b, f"{W0_FILE}.{i}", after_final_test=True)
        p1, _ = w1.build(cfg, w1reg, a, b, f"{W1_FILE}.{i}", after_final_test=True)
        parts += [str(p0), str(p1)]
    for f, ps in ((W0_FILE, parts[0::2]), (W1_FILE, parts[1::2])):
        with (cfg.data_dir / f).open("w") as out:
            for p in ps:
                out.write(Path(p).read_text())
                Path(p).unlink()
    build_hourly(cfg.data_dir, cfg.study_start, today)
    keys = features.keys_for(selection.load_frozen(cfg), cfg.scarcity.hubs)
    days = (
        DateSpan(start=tr["start"], end=tr["end"]).days() + DateSpan(start=te["start"], end=te["end"]).days()
    )
    features.build(cfg, keys, days=days, exclude=cfg.lockbox, out_file=FUND)


def run(cfg: Config, today: dt.date | None = None) -> dict[str, Any]:
    """Run the registered confirmation once (re-runs only with an identical registration)."""
    reg, reg_hash = load_registration()
    today = today or dt.datetime.now(CPT).date()
    check_ready(cfg, reg, today)
    out_path = cfg.data_dir / SCORES
    if out_path.exists() and json.loads(out_path.read_text())["registration_hash"] != reg_hash:
        raise NotYet("the confirmation already ran under a different registration")
    build_inputs(cfg, reg, today)
    tr, te = reg["train"], reg["test"]
    taus, s3 = cfg.benchmarks.quantiles, cfg.stage3
    side = _side(cfg)
    names = sorted({n for v in side.values() for n in v})
    rows = features.load(cfg.data_dir / FUND)
    base = walkforward.feature_names(rows)
    pmap = ablation.placebo_map(
        sorted({k[0] for k in side}), cfg.stage5.placebo.min_shift_days, cfg.stage5.placebo.seed
    )
    paths = selection.load_frozen(cfg)
    con = connect()
    hourly_view(con, cfg.data_dir, (cfg.lockbox.start, cfg.lockbox.end))
    tgt = walkforward._targets(con, cfg, paths, te["end"])
    bench = walkforward._bench(con, cfg)
    cutoff = cfg.lockbox.window().start
    params = cfg.stage5b.lgbm.model_dump()
    nan = [math.nan] * len(names)

    def mat(rs: Sequence[dict[str, Any]], v: str) -> tuple[models.Arr, list[str]]:
        X = walkforward.matrix(rs, base)
        if v == "fundamentals":
            return X, list(base)
        extra = []
        for r in rs:
            d = r["delivery_date"] if v == f"plus_{TAG}" else pmap.get(r["delivery_date"])
            got = side.get((d, r["he"], r["dst_flag"])) if d else None
            extra.append([got.get(n, math.nan) for n in names] if got else nan)
        return np.hstack([X, np.array(extra, dtype=np.float64)]), [*base, *names]

    by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_key[r["key"]].append(r)
    preds: list[dict[str, Any]] = []
    for p in paths:
        t = tgt[p.name]
        trr = [
            r
            for r in by_key[p.name]
            if tr["start"] <= r["delivery_date"] <= tr["end"]
            and r["hour_start"] in t
            and t[r["hour_start"]][1] < cutoff
        ]
        ter = [
            r
            for r in by_key[p.name]
            if te["start"] <= r["delivery_date"] <= te["end"] and r["hour_start"] in t
        ]
        mkt = {r["hour_start"]: ablation._market(bench, p.name, r["hour_start"], taus) for r in trr + ter}
        trr = [r for r in trr if mkt[r["hour_start"]] is not None]
        ter = [r for r in ter if mkt[r["hour_start"]] is not None]
        if not trr or not ter:
            continue
        ytr = np.array([t[r["hour_start"]][0] for r in trr])
        btr = np.array([mkt[r["hour_start"]] for r in trr])
        bte = np.array([mkt[r["hour_start"]] for r in ter])
        out = {}
        for v in reg["variants"]:
            Xtr, nm = mat(trr, v)
            Xte, _ = mat(ter, v)
            out[v] = models.AnchoredQuantile(taus, params, s3.seed, nm).fit(Xtr, ytr, btr).predict(Xte, bte)
        for i, r in enumerate(ter):
            h = r["hour_start"]
            preds.append(
                {
                    "key": p.name,
                    "fold": "confirm",
                    "delivery_date": r["delivery_date"],
                    "y": t[h][0],
                    "market_dist": mkt[h],
                    **{v: out[v][i].tolist() for v in reg["variants"]},
                }
            )
    per_path = sidescreen.score(cfg, {**reg, "screen": {"gate": {"min_paths": 3}}}, preds, TAG)
    s = {
        "registration_hash": reg_hash,
        "gate": gate(cfg, preds),
        "per_path": per_path["paths"],
        "features": names,
    }
    out_path.write_text(json.dumps(s, indent=1, default=str))
    trial = trials.record(
        cfg.data_dir / TRIAL_LOG, "side_weather_confirm", {"registration_hash": reg_hash}, {"gate": s["gate"]}
    )
    REPORT.write_text(report(reg_hash, s, trial))
    log.info("weather_confirm_done", trial=trial, gate=s["gate"])
    return s


def report(reg_hash: str, s: dict[str, Any], trial: str) -> str:
    """Markdown report of the confirmation."""
    g = s["gate"]

    def ci(x: dict[str, Any]) -> str:
        return f"{x['skill']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]"

    L = [
        "# Side project 2, confirmation: combined weather layer (W0 + W1) on new data",
        "",
        f"Registration `{REGISTRATION}` (hash `{reg_hash}`), written 2026-11-28. Trial `{trial}`. "
        "Trained once on Dec 7, 2025 - Aug 31, 2026; tested on Mar 1 - May 31, 2027 with no retraining.",
        "",
        f"**Result: {'PASS' if g['pass'] else 'FAIL'}.** Pooled skill over the core paths: plus_weather "
        f"{ci(g['pooled_plus'])}, placebo {ci(g['pooled_placebo'])} ({g['pooled_plus']['days']} days).",
        "",
        "| path | plus_weather vs fundamentals | placebo vs fundamentals | plus_weather vs market_dist |",
        "|---|---|---|---|",
    ]
    for p, r in s["per_path"].items():
        L.append(
            f"| `{p}` | {ci(r[f'plus_{TAG}']['vs_fundamentals'])} | "
            f"{ci(r[f'placebo_{TAG}']['vs_fundamentals'])} | {ci(r[f'plus_{TAG}']['vs_market_dist'])} |"
        )
    return "\n".join(L) + "\n"


def clean(cfg: Config, *, yes: bool) -> list[Path]:
    """The confirmation's derived files and stored weather; deleted only with `yes`."""
    return sidescreen.clean(cfg, load_registration()[0], yes=yes)
