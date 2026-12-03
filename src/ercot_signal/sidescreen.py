"""Shared runner for the side screens (W0, W1): the market-anchored model with fundamentals alone, with
side features added, and with a placebo (side features of a random day 3-33 days earlier), on the Stage 3
walk-forward months, scored only on outcomes public before the lockbox began.

Outside the final test: `final.py` does not import this module.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import shutil
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from . import ablation, features, log, metrics, models, selection, trials, walkforward
from .config import Config
from .db import connect
from .events import TRIAL_LOG, check_window
from .targets import hourly_view


def run(
    cfg: Config,
    reg: dict[str, Any],
    reg_hash: str,
    tag: str,
    side: dict[tuple[dt.date, int, str], dict[str, float]],
    *,
    reg_path: Path,
    title: str,
    notes: Sequence[str] = (),
) -> dict[str, Any]:
    """Run a registered side screen once on `side` features ({(date, he, dst_flag): features}).

    Variants are fundamentals, plus_<tag> and placebo_<tag> (the side features of a random day 3-33 days
    earlier). Writes derived/side_<tag>_scores.json and reports/side_<tag>.md, and logs the trial.
    """
    s3, taus = cfg.stage3, cfg.benchmarks.quantiles
    end = s3.evaluation_end
    check_window(cfg, s3.first_feature_day, end)
    if reg["variants"] != ["fundamentals", f"plus_{tag}", f"placebo_{tag}"]:
        raise ValueError(f"variants must be fundamentals, plus_{tag}, placebo_{tag}")
    w0 = side
    w0_names = sorted({n for v in w0.values() for n in v})
    rows = features.load(cfg.data_dir / reg["fundamentals_file"])
    base = walkforward.feature_names(rows)
    pmap = ablation.placebo_map(
        sorted({k[0] for k in w0}), cfg.stage5.placebo.min_shift_days, cfg.stage5.placebo.seed
    )
    paths = selection.load_frozen(cfg)
    con = connect()
    hourly_view(con, cfg.data_dir, (cfg.lockbox.start, cfg.lockbox.end))
    tgt = walkforward._targets(con, cfg, paths, end)
    bench = walkforward._bench(con, cfg)
    cutoff = cfg.lockbox.window().start
    params = cfg.stage5b.lgbm.model_dump()
    by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_key[r["key"]].append(r)
    nan_w0 = [math.nan] * len(w0_names)

    def mat(rs: Sequence[dict[str, Any]], variant: str) -> tuple[models.Arr, list[str]]:
        X = walkforward.matrix(rs, base)
        if variant == "fundamentals":
            return X, list(base)
        extra = []
        for r in rs:
            d = r["delivery_date"] if variant == f"plus_{tag}" else pmap.get(r["delivery_date"])
            got = w0.get((d, r["he"], r["dst_flag"])) if d else None
            extra.append([got.get(n, math.nan) for n in w0_names] if got else nan_w0)
        return np.hstack([X, np.array(extra, dtype=np.float64)]), [*base, *w0_names]

    preds: list[dict[str, Any]] = []
    for fold in walkforward.folds(cfg):
        for p in paths:
            tr, te = walkforward._split(by_key[p.name], tgt[p.name], fold)
            te = [r for r in te if tgt[p.name][r["hour_start"]][1] < cutoff]
            mkt = {r["hour_start"]: ablation._market(bench, p.name, r["hour_start"], taus) for r in tr + te}
            tr = [r for r in tr if mkt[r["hour_start"]] is not None]
            te = [r for r in te if mkt[r["hour_start"]] is not None]
            if not tr or not te:
                continue
            ytr = np.array([tgt[p.name][r["hour_start"]][0] for r in tr])
            btr = np.array([mkt[r["hour_start"]] for r in tr])
            bte = np.array([mkt[r["hour_start"]] for r in te])
            out = {}
            for v in reg["variants"]:
                Xtr, names = mat(tr, v)
                Xte, _ = mat(te, v)
                out[v] = (
                    models.AnchoredQuantile(taus, params, s3.seed, names).fit(Xtr, ytr, btr).predict(Xte, bte)
                )
            for i, r in enumerate(te):
                h = r["hour_start"]
                preds.append(
                    {
                        "key": p.name,
                        "fold": fold.month,
                        "delivery_date": r["delivery_date"],
                        "y": tgt[p.name][h][0],
                        "market_dist": mkt[h],
                        **{v: out[v][i].tolist() for v in reg["variants"]},
                    }
                )
        log.info("side_fold_done", tag=tag, month=fold.month)
    s = score(cfg, reg, preds, tag)
    s.update(registration_hash=reg_hash, side_features=w0_names)
    (cfg.data_dir / f"derived/side_{tag}_scores.json").write_text(json.dumps(s, indent=1, default=str))
    trial = trials.record(
        cfg.data_dir / TRIAL_LOG,
        f"side_{tag}_screen",
        {"registration_hash": reg_hash, "registration": json.loads(json.dumps(reg, default=str))},
        {"gate": s["gate"]},
    )
    Path(f"reports/side_{tag}.md").write_text(
        report(cfg, reg, reg_hash, s, trial, tag, reg_path, title, notes)
    )
    log.info("side_screen_done", tag=tag, trial=trial, gate=s["gate"])
    return s


def score(cfg: Config, reg: dict[str, Any], preds: Sequence[dict[str, Any]], tag: str) -> dict[str, Any]:
    """Pinball per variant, day-block bootstrap skill vs fundamentals and market_dist, DM, and the gate."""
    taus, bs = cfg.benchmarks.quantiles, cfg.stage5.bootstrap
    ms = [*reg["variants"], "market_dist"]
    lo, hi = taus.index(min(taus)), taus.index(max(taus))
    out: dict[str, Any] = {"paths": {}}
    for key in sorted({p["key"] for p in preds}):
        ps = [p for p in preds if p["key"] == key]
        loss = {m: ablation._hour_losses(ps, m, taus) for m in ms}
        dates = [p["delivery_date"] for p in ps]
        day = {m: list(metrics.day_losses(dates, loss[m]).values()) for m in ms}
        res: dict[str, Any] = {"hours": len(ps), "days": len(day["market_dist"])}
        for m in ms:
            res[m] = {
                "pinball": sum(loss[m]) / len(ps),
                "coverage_90": metrics.coverage(
                    [p["y"] for p in ps], [p[m][lo] for p in ps], [p[m][hi] for p in ps]
                ),
            }
        for m in reg["variants"]:
            for ref in ("fundamentals", "market_dist"):
                if m == ref:
                    continue
                pt, a, b = metrics.block_bootstrap_skill(
                    day[m], day[ref], bs.reps, bs.block_days, bs.seed, bs.ci
                )
                dm, pv = metrics.diebold_mariano(day[m], day[ref], cfg.stage5.dm_lag_days)
                res[m][f"vs_{ref}"] = {"skill": pt, "ci": [a, b], "dm": dm, "p": pv}
        out["paths"][key] = res
    per = {}
    for p in cfg.stage5.g1.core_paths:
        r = out["paths"].get(p)
        if r:
            per[p] = {
                "gain": r[f"plus_{tag}"]["vs_fundamentals"]["ci"][0] > 0,
                "placebo_gain_vanishes": r[f"placebo_{tag}"]["vs_fundamentals"]["ci"][0] <= 0,
            }
    need = reg["screen"]["gate"]["min_paths"]
    counts = {k: sum(v[k] for v in per.values()) for k in ("gain", "placebo_gain_vanishes")}
    out["gate"] = {"per_path": per, "counts": counts, "pass": all(c >= need for c in counts.values())}
    return out


def report(
    cfg: Config,
    reg: dict[str, Any],
    reg_hash: str,
    s: dict[str, Any],
    trial: str,
    tag: str,
    reg_path: Path,
    title: str,
    notes: Sequence[str],
) -> str:
    """Markdown report of a side screen."""
    g = s["gate"]

    def ci(x: dict[str, Any]) -> str:
        return f"{x['skill']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]"

    L = [
        f"# {title}, screen",
        "",
        f"Walk-forward months {', '.join(cfg.stage3.test_months)} (outcomes public before the lockbox "
        "began). Market-anchored model with `stage5b.lgbm` settings. "
        f"Registration `{reg_path}` (hash `{reg_hash}`), written before this run. Trial `{trial}`.",
        "",
        *[x for n in notes for x in (f"Note: {n}", "")],
        "## Gate",
        "",
        f"| core path | {tag.upper()} beats fundamentals | placebo gain vanishes |",
        "|---|---|---|",
    ]
    for p, v in g["per_path"].items():
        L.append(
            f"| `{p}` | {'yes' if v['gain'] else 'no'} | {'yes' if v['placebo_gain_vanishes'] else 'no'} |"
        )
    L += [
        "",
        f"**{tag.upper()} screen: {'PASS' if g['pass'] else 'FAIL'}** "
        f"(need {reg['screen']['gate']['min_paths']} of "
        f"{len(cfg.stage5.g1.core_paths)} on each column; counts {g['counts']}).",
        "",
        "## Pinball skill (95% day-block bootstrap)",
        "",
        "| path | days | variant | pinball | vs fundamentals | DM p | vs market_dist | 90% coverage |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for p, r in s["paths"].items():
        for v in reg["variants"]:
            x = r[v]
            vf = x.get("vs_fundamentals")
            L.append(
                f"| `{p}` | {r['days']} | {v} | {x['pinball']:.3f} | {ci(vf) if vf else '-'} | "
                f"{vf['p']:.3f} | "
                if vf
                else f"| `{p}` | {r['days']} | {v} | {x['pinball']:.3f} | - | - | "
            )
            L[-1] += f"{ci(x['vs_market_dist'])} | {x['coverage_90']:.2f} |"
        L.append(
            f"| `{p}` | | market_dist | {r['market_dist']['pinball']:.3f} | | | |"
            f" {r['market_dist']['coverage_90']:.2f} |"
        )
    names = s["side_features"]
    L += ["", f"{tag.upper()} features ({len(names)}): " + ", ".join(f"`{n}`" for n in names), ""]
    return "\n".join(L)


def clean(cfg: Config, reg: dict[str, Any], *, yes: bool) -> list[Path]:
    """Derived files and directories listed in a registration's `cleanup`; deleted only with `yes`.

    The registration, report and trial-log entry are never listed, so they stay as the record.
    """
    c = reg["cleanup"]
    paths = [cfg.data_dir / f for f in [*c.get("files", []), *c.get("dirs", [])]]
    found = [p for p in paths if p.exists()]
    if yes:
        for p in found:
            shutil.rmtree(p) if p.is_dir() else p.unlink()
        log.info("side_cleaned", paths=[str(p) for p in found])
    return found
