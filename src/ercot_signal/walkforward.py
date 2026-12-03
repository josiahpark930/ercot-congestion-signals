"""Expanding-window walk-forward evaluation with monthly retraining and a purge gap.

For a test month starting on day M, a model is trained once on rows with delivery day before
M - purge_days whose target was public before the first decision time of the month, then
predicts every hour of the month. The lockbox is never read: every test day must precede it.
"""

from __future__ import annotations

import datetime as dt
import itertools
import json
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import numpy as np

from . import benchmarks, features, log, metrics, models, selection, targets, trials
from .config import Config, PathSpec
from .db import connect
from .timeutil import decision_time

NON_FEATURES = {"delivery_date", "hour_start", "decision_time", "dst_flag", "key"}
PREDICTIONS_FILE = "derived/stage3_predictions.jsonl"


@dataclass
class Fold:
    """One monthly test block."""

    month: str
    start: dt.date
    end: dt.date
    train_end: dt.date  # last delivery day allowed in training
    train_cutoff: dt.datetime  # targets must be public before this


def folds(
    cfg: Config, months: Sequence[str] | None = None, end: dt.date | None = None, token: object = None
) -> list[Fold]:
    """Monthly folds; anything touching the lockbox needs a lockbox token."""
    s3 = cfg.stage3
    last = end or s3.evaluation_end
    out = []
    for m in months or s3.test_months:
        start = dt.date.fromisoformat(f"{m}-01")
        nxt = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        stop = min(nxt - dt.timedelta(days=1), last)
        if stop >= cfg.lockbox.start and start <= cfg.lockbox.end and token is None:
            raise ValueError(f"fold {m} reaches the lockbox")
        if start > cfg.lockbox.end:
            raise ValueError(f"fold {m} is after the lockbox")
        stop = min(stop, cfg.lockbox.end) if token is not None else stop
        out.append(
            Fold(
                m,
                start,
                stop,
                start - dt.timedelta(days=s3.purge_days + 1),
                decision_time(start, cfg.decision.time, cfg.decision.lead_days),
            )
        )
    return out


def dev_fold(cfg: Config, look: str) -> Fold:
    """A look at the final test's development check: one fold after the lockbox, trained once on
    days before it.

    Training targets must have been public before the lockbox began, so nothing published during
    the lockbox reaches the model. Every look trains on the same rows; only the test end differs.
    """
    ft, lb = cfg.final_test, cfg.lockbox
    ft.check(lb)
    return Fold(look, ft.dev.test_start, ft.look(look).test_end, ft.dev.train_end, lb.window().start)


def feature_names(rows: Sequence[dict[str, Any]]) -> list[str]:
    """Numeric feature columns in a stable order."""
    return sorted(k for k in rows[0] if k not in NON_FEATURES)


def matrix(rows: Sequence[dict[str, Any]], names: Sequence[str]) -> models.Arr:
    """Rows to a float matrix (None -> NaN)."""
    return np.array(
        [[math.nan if r[n] is None else float(r[n]) for n in names] for r in rows], dtype=np.float64
    )


def _targets(
    con: duckdb.DuckDBPyConnection, cfg: Config, paths: Sequence[PathSpec], end: dt.date | None = None
) -> dict[str, dict[Any, Any]]:
    """{key: {hour_start: (value, known_at)}} for DART paths and scarcity labels."""
    targets.register_paths(con, paths)
    out: dict[str, dict[Any, Any]] = defaultdict(dict)
    for k, h, v, kn in con.execute(
        "SELECT path, hour_start, dart, known_at FROM path_hours WHERE complete"
    ).fetchall():
        out[k][h] = (v, kn)
    days = _days(cfg.study_start, end or cfg.stage3.evaluation_end)
    targets.register_decisions(con, days, cfg.decision.time, cfg.decision.lead_days)
    sc = cfg.scarcity
    targets.register_scarcity(
        con, sc.hubs, sc.thresholds_usd, sc.percentile, sc.percentile_window_days, cfg.study_start
    )
    for k, h, v, kn in con.execute(
        "SELECT target, hour_start, value, known_at FROM scarcity WHERE value IS NOT NULL"
    ).fetchall():
        out[k][h] = (v, kn)
    return out


def _days(a: dt.date, b: dt.date) -> list[dt.date]:
    return [a + dt.timedelta(days=i) for i in range((b - a).days + 1)]


def _bench(
    con: duckdb.DuckDBPyConnection, cfg: Config
) -> dict[tuple[str, Any, str], tuple[float, list[float]]]:
    """Stage 2 benchmarks for every day up to evaluation_end: {(key, hour, name): (mean, q)}."""
    b = cfg.benchmarks
    out: dict[tuple[str, Any, str], tuple[float, list[float]]] = {}
    benchmarks.register_series_from_paths(con, str(cfg.study_start))
    benchmarks.build(con, b.quantiles, b.climatology_min_days, b.fallback_window_days, include_rt_eq_da=True)
    for k, h, n, m, q in con.execute("SELECT key, hour_start, name, mean, q FROM bench").fetchall():
        out[(k, h, n)] = (m, q)
    benchmarks.register_series_from_scarcity(con, str(cfg.study_start))
    benchmarks.build(con, b.quantiles, b.climatology_min_days, b.fallback_window_days, include_rt_eq_da=False)
    for k, h, n, m, q in con.execute("SELECT key, hour_start, name, mean, q FROM bench").fetchall():
        out[(k, h, n)] = (m, q)
    return out


def run(cfg: Config) -> dict[str, Any]:
    """Fit and predict every fold; returns scores and writes predictions."""
    s3, taus = cfg.stage3, cfg.benchmarks.quantiles
    paths = selection.load_frozen(cfg)
    rows = features.load(cfg.data_dir / features.FEATURES_FILE)
    names = feature_names(rows)
    con = connect()
    targets.hourly_view(con, cfg.data_dir)
    tgt = _targets(con, cfg, paths)
    bench = _bench(con, cfg)
    by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_key[r["key"]].append(r)
    params = s3.lgbm.model_dump()
    preds: list[dict[str, Any]] = []
    crossings: dict[str, int] = defaultdict(int)
    fl = folds(cfg)
    for fold in fl:
        for p in paths:
            tr, te = _split(by_key[p.name], tgt[p.name], fold)
            if not tr or not te:
                continue
            Xtr, ytr = matrix(tr, names), np.array([tgt[p.name][r["hour_start"]][0] for r in tr])
            Xte = matrix(te, names)
            q_models: dict[str, Any] = {
                "lgbm": models.LgbmQuantile(taus, params, s3.seed, names),
                "ridge": models.RidgeQuantile(taus, s3.ridge_alpha),
                "qrf": models.Qrf(taus, s3.qrf.model_dump(), s3.seed),
            }
            out_q = {}
            for name, m in q_models.items():
                out_q[name] = m.fit(Xtr, ytr).predict(Xte)
                if name == "lgbm":
                    crossings[p.name] += m.crossings
            tail = models.TwoPart(s3.tail_usd, params, s3.seed, names).fit(Xtr, ytr).predict(Xte)
            up_rate = float((ytr >= s3.tail_usd).mean())
            down_rate = float((ytr <= -s3.tail_usd).mean())
            for i, r in enumerate(te):
                h = r["hour_start"]
                y = tgt[p.name][h][0]
                rec: dict[str, Any] = {
                    "kind": "dart",
                    "key": p.name,
                    "fold": fold.month,
                    "hour_start": h,
                    "delivery_date": r["delivery_date"],
                    "he": r["he"],
                    "y": y,
                }
                for name, q in out_q.items():
                    rec[name] = q[i].tolist()
                for bn in ("rt_eq_da", "persistence", "climatology"):
                    got = bench.get((p.name, h, bn))
                    rec[bn] = list(got[1]) if got else None
                if rec["climatology"]:
                    med = rec["climatology"][len(taus) // 2]
                    rec["market_dist"] = [v - med for v in rec["climatology"]]
                rec["tail"] = {k: float(v[i]) for k, v in tail.items()}
                rec["tail_train_rate"] = {"p_up": up_rate, "p_down": down_rate}
                preds.append(rec)
        for hub in cfg.scarcity.hubs:
            for label in sorted(k for k in tgt if k.startswith(f"{hub}:")):
                tr, te = _split(by_key[hub], tgt[label], fold)
                if not tr or not te:
                    continue
                Xtr, ytr = matrix(tr, names), np.array([tgt[label][r["hour_start"]][0] for r in tr])
                Xte = matrix(te, names)
                pl = (
                    models.LgbmBinary(params, s3.seed, names, s3.scarcity_monotone).fit(Xtr, ytr).predict(Xte)
                )
                pr = models.LogisticRidge(s3.ridge_alpha).fit(Xtr, ytr).predict(Xte)
                for i, r in enumerate(te):
                    h = r["hour_start"]
                    clim = bench.get((label, h, "climatology"))
                    pers = bench.get((label, h, "persistence"))
                    preds.append(
                        {
                            "kind": "scarcity",
                            "key": label,
                            "fold": fold.month,
                            "hour_start": h,
                            "delivery_date": r["delivery_date"],
                            "he": r["he"],
                            "y": tgt[label][h][0],
                            "lgbm": float(pl[i]),
                            "logit": float(pr[i]),
                            "climatology": clim[0] if clim else None,
                            "persistence": pers[0] if pers else None,
                        }
                    )
        log.info("fold_done", month=fold.month)
    out = cfg.data_dir / PREDICTIONS_FILE
    with out.open("w") as f:
        for p_ in preds:
            f.write(json.dumps(p_, default=str) + "\n")
    scores = score(preds, taus, s3.tail_usd)
    scores["lgbm_rows_needing_sort"] = dict(crossings)
    scores["features"] = names
    scores["folds"] = [f.__dict__ for f in fl]
    return scores


def _split(
    rows: Sequence[dict[str, Any]], tgt: dict[Any, Any], fold: Fold
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Training rows (purged, target public before the fold) and test rows with a target."""
    tr = [
        r
        for r in rows
        if r["delivery_date"] <= fold.train_end
        and r["hour_start"] in tgt
        and tgt[r["hour_start"]][1] < fold.train_cutoff
    ]
    te = [r for r in rows if fold.start <= r["delivery_date"] <= fold.end and r["hour_start"] in tgt]
    return tr, te


QMODELS = ("lgbm", "ridge", "qrf", "rt_eq_da", "market_dist", "persistence", "climatology")


def score(preds: Sequence[dict[str, Any]], taus: Sequence[float], tail_usd: float) -> dict[str, Any]:
    """Scores on hours where every forecast exists."""
    lo, hi = taus.index(min(taus)), taus.index(max(taus))
    q25, q75 = taus.index(0.25), taus.index(0.75)
    out: dict[str, Any] = {"dart": {}, "tail": {}, "scarcity": {}}
    dart = [p for p in preds if p["kind"] == "dart" and all(p.get(m) for m in QMODELS)]
    for key in sorted({p["key"] for p in dart}):
        ps = [p for p in dart if p["key"] == key]
        ys = [p["y"] for p in ps]
        big_days = {p["delivery_date"] for p in ps if abs(p["y"]) >= tail_usd}
        tail_ps = [p for p in ps if p["delivery_date"] in big_days]
        res: dict[str, Any] = {"hours": len(ps), "large_move_days": len(big_days)}
        for m in QMODELS:
            qs = [p[m] for p in ps]
            res[m] = {
                "pinball": metrics.mean_pinball(ys, qs, taus),
                "pinball_large_move_days": metrics.mean_pinball(
                    [p["y"] for p in tail_ps], [p[m] for p in tail_ps], taus
                ),
                "coverage_90": metrics.coverage(ys, [q[lo] for q in qs], [q[hi] for q in qs]),
                "coverage_50": metrics.coverage(ys, [q[q25] for q in qs], [q[q75] for q in qs]),
            }
        for m in QMODELS:
            for ref in ("rt_eq_da", "market_dist", "climatology"):
                res[m][f"skill_vs_{ref}"] = metrics.skill(res[m]["pinball"], res[ref]["pinball"])
        by_fold: dict[str, Any] = {}
        for f in sorted({p["fold"] for p in ps}):
            fp = [p for p in ps if p["fold"] == f]
            fy = [p["y"] for p in fp]
            by_fold[f] = {
                m: metrics.mean_pinball(fy, [p[m] for p in fp], taus)
                for m in ("lgbm", "market_dist", "climatology")
            }
        res["by_fold"] = by_fold
        out["dart"][key] = res
        t: dict[str, Any] = {}
        for side, sign in (("p_up", 1), ("p_down", -1)):
            ev = [float(sign * p["y"] >= tail_usd) for p in ps]
            pm = [p["tail"][side] for p in ps]
            pc = [p["tail_train_rate"][side] for p in ps]
            t[side] = {
                "events": int(sum(ev)),
                "brier_model": metrics.brier(ev, pm),
                "brier_train_rate": metrics.brier(ev, pc),
                "brier_skill": metrics.skill(metrics.brier(ev, pm), metrics.brier(ev, pc)),
                "pr_auc_model": metrics.average_precision(ev, pm),
                "base_rate": sum(ev) / len(ev),
            }
        out["tail"][key] = t
    sc = [
        p
        for p in preds
        if p["kind"] == "scarcity" and p["climatology"] is not None and p["persistence"] is not None
    ]
    for key in sorted({p["key"] for p in sc}):
        ps = [p for p in sc if p["key"] == key]
        ys = [p["y"] for p in ps]
        res = {"hours": len(ps), "events": int(sum(ys))}
        for m in ("lgbm", "logit", "climatology", "persistence"):
            pr = [p[m] for p in ps]
            res[m] = {"brier": metrics.brier(ys, pr), "pr_auc": metrics.average_precision(ys, pr)}
        for m in ("lgbm", "logit", "persistence"):
            res[m]["brier_skill_vs_climatology"] = metrics.skill(res[m]["brier"], res["climatology"]["brier"])
        res["lgbm_reliability"] = reliability(ys, [p["lgbm"] for p in ps])
        out["scarcity"][key] = res
    return out


def reliability(
    ys: Sequence[float], ps: Sequence[float], edges: Sequence[float] = (0, 0.02, 0.05, 0.1, 0.2, 0.5, 1.01)
) -> list[dict[str, Any]]:
    """Mean forecast vs observed frequency per probability bin."""
    out = []
    for a, b in itertools.pairwise(edges):
        sel = [(y, p) for y, p in zip(ys, ps, strict=True) if a <= p < b]
        if sel:
            out.append(
                {
                    "bin": f"{a:g}-{min(b, 1):g}",
                    "n": len(sel),
                    "mean_p": sum(p for _, p in sel) / len(sel),
                    "observed": sum(y for y, _ in sel) / len(sel),
                }
            )
    return out


def log_trial(cfg: Config, scores: dict[str, Any]) -> str:
    """Record this walk-forward configuration and its headline scores."""
    head = {k: {m: v[m]["pinball"] for m in QMODELS} for k, v in scores["dart"].items()}
    return trials.record(
        cfg.trial_log,
        "stage3_walkforward",
        {
            "stage3": cfg.stage3.model_dump(mode="json"),
            "benchmarks": cfg.benchmarks.model_dump(mode="json"),
            "decision": cfg.decision.model_dump(),
            "features": scores["features"],
            "paths": [p.name for p in selection.load_frozen(cfg)],
        },
        {"pinball": head, "scarcity": {k: v["lgbm"] for k, v in scores["scarcity"].items()}},
    )


def write(path: Path, scores: dict[str, Any]) -> None:
    """Save full scores as JSON."""
    path.write_text(json.dumps(scores, indent=1, default=str))


def report(cfg: Config, s: dict[str, Any], trial_id: str) -> str:
    """Markdown summary of the walk-forward."""
    L = [
        "# Stage 3 walk-forward: fundamentals only",
        "",
        f"Test months {', '.join(cfg.stage3.test_months)} (to {cfg.stage3.evaluation_end}); "
        f"expanding window from {cfg.study_start}; retrained monthly; purge {cfg.stage3.purge_days} days "
        "and targets public before the month's first decision. "
        f"Lockbox {cfg.lockbox.start} to {cfg.lockbox.end} not read. Trial `{trial_id}`.",
        "",
        "Hyperparameters fixed in config, not tuned on these months. "
        "`market_dist` is the fair market benchmark: "
        "climatology's DART spread re-centred so its median is 0 (RT = DA in the middle).",
        "",
        "## DART quantiles (pinball, lower is better)",
        "",
        "| path | hours | LightGBM | ridge | QRF | RT=DA | market_dist | climatology | persistence |"
        " LGBM skill vs market_dist | LGBM 90% cov | LGBM 50% cov |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for k, v in s["dart"].items():
        L.append(
            f"| `{k}` | {v['hours']} | "
            + " | ".join(
                f"{v[m]['pinball']:.3f}"
                for m in ("lgbm", "ridge", "qrf", "rt_eq_da", "market_dist", "climatology", "persistence")
            )
            + f" | {v['lgbm']['skill_vs_market_dist']:+.3f} | {v['lgbm']['coverage_90']:.2f} |"
            f" {v['lgbm']['coverage_50']:.2f} |"
        )
    L += [
        "",
        "On days with an hour of |DART| >= $20 only:",
        "",
        "| path | days | LightGBM | QRF | market_dist | climatology |",
        "|---|---|---|---|---|---|",
    ]
    for k, v in s["dart"].items():
        L.append(
            f"| `{k}` | {v['large_move_days']} | "
            + " | ".join(
                f"{v[m]['pinball_large_move_days']:.3f}"
                for m in ("lgbm", "qrf", "market_dist", "climatology")
            )
            + " |"
        )
    L += ["", "By month (LightGBM / market_dist):", ""]
    for k, v in s["dart"].items():
        L.append(
            f"- `{k}`: "
            + "; ".join(f"{f} {x['lgbm']:.2f} / {x['market_dist']:.2f}" for f, x in v["by_fold"].items())
        )
    L += [
        "",
        "LightGBM rows whose raw quantiles crossed and were sorted: "
        + ", ".join(f"`{k}` {n}" for k, n in s["lgbm_rows_needing_sort"].items()),
        "",
        f"## Two-part tail model (event: DART >= +${cfg.stage3.tail_usd:g} or <= -${cfg.stage3.tail_usd:g})",
        "",
        "Reference: the training-window event rate.",
        "",
        "| path | side | events | base rate | Brier skill | PR-AUC |",
        "|---|---|---|---|---|---|",
    ]
    for k, v in s["tail"].items():
        for side, x in v.items():
            L.append(
                f"| `{k}` | {side} | {x['events']} | {x['base_rate']:.3f} | {x['brier_skill']:+.3f} |"
                f" {x['pr_auc_model']:.3f} |"
            )
    L += [
        "",
        "## Scarcity probabilities",
        "",
        "| target | hours | events | Brier LGBM | Brier logit | Brier clim | LGBM skill vs clim |"
        " PR-AUC LGBM | PR-AUC clim |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for k, v in s["scarcity"].items():
        L.append(
            f"| `{k}` | {v['hours']} | {v['events']} | {v['lgbm']['brier']:.4f} | {v['logit']['brier']:.4f} |"
            f" {v['climatology']['brier']:.4f} | {v['lgbm']['brier_skill_vs_climatology']:+.3f} |"
            f" {v['lgbm']['pr_auc']:.3f} | {v['climatology']['pr_auc']:.3f} |"
        )
    L += ["", "LightGBM reliability (mean forecast vs observed):", ""]
    for k, v in s["scarcity"].items():
        L.append(
            f"- `{k}`: "
            + "; ".join(
                f"{b['bin']}: n={b['n']}, {b['mean_p']:.3f} vs {b['observed']:.3f}"
                for b in v["lgbm_reliability"]
            )
        )
    L += ["", f"Features ({len(s['features'])}): " + ", ".join(f"`{n}`" for n in s["features"]), ""]
    return "\n".join(L)
