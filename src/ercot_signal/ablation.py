"""Stage 5: ablation of text features on the Stage 3 folds, statistics, placebo and gate G1.

Variants share folds, hyperparameters, seeds and training rows; only the columns differ:
* fundamentals - the Stage 3 features;
* plus_a       - + structured item features (outages; rule or LLM extraction of Operations Messages);
* plus_b       - + embedding components (PCA fitted on each fold's training items only);
* plus_ab      - both;
* placebo_ab   - plus_ab, but every day (train and test) carries the text features of a random earlier
                 day 3-33 days before it. Text from the past only, so the placebo can never see the
                 future; any gain it keeps comes from seasonality or slow-moving state, not the day's news.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

import numpy as np

from . import embed, features, log, metrics, models, selection, targets, textfeat, trials, walkforward
from .config import Config, DateSpan
from .db import connect
from .timeutil import decision_time

GROUPS: dict[str, tuple[str, ...]] = {
    "forecasts": ("load_", "wind_", "solar_", "netload", "evening_ramp"),
    "market_lags": ("dart_", "da_spread_", "rt_spread_"),
    "congestion": ("dam_prev_", "sced_"),
    "calendar": ("he", "dow", "month", "holiday_or_weekend"),
    "text_a_messages": ("text_gap", "ops_", "llm_"),
    "text_a_outages": ("out_",),
    "text_a_notices": ("ntc_",),
    "ruc_constraints": ("hruc_", "wruc_"),
    "text_b_embeddings": ("emb_",),
}
VARIANTS_A = {"plus_a", "plus_ab", "placebo_ab"}
VARIANTS_B = {"plus_b", "plus_ab", "placebo_ab"}


def group_of(name: str) -> str:
    """Feature group for permutation importance."""
    if name in GROUPS["calendar"]:
        return "calendar"
    for g, prefixes in GROUPS.items():
        if g != "calendar" and name.startswith(prefixes):
            return g
    return "other"


def placebo_map(days: Sequence[dt.date], min_shift: int, seed: int, span: int = 33) -> dict[dt.date, dt.date]:
    """Each day -> a random earlier day between `min_shift` and `span` days before it (if any)."""
    rng = random.Random(seed)
    have = set(days)
    out = {}
    for d in sorted(days):
        cands = [
            d - dt.timedelta(days=k) for k in range(min_shift, span + 1) if d - dt.timedelta(days=k) in have
        ]
        if cands:
            out[d] = rng.choice(cands)
    return out


def run(
    cfg: Config,
    *,
    months: Sequence[str] | None = None,
    end: dt.date | None = None,
    anchored: bool = False,
    token: object = None,
    features_file: str | None = None,
    text_file: str | None = None,
    fold_list: Sequence[walkforward.Fold] | None = None,
    exclude: DateSpan | None = None,
    gate_ci: float | None = None,
) -> dict[str, Any]:
    """Fit every variant on every fold; returns predictions-derived scores.

    `anchored` uses the Stage 5b market-anchored model and its damped settings. Months, end date,
    a lockbox token and alternative feature files are for Stage 5b; defaults reproduce Stage 5.
    The final test's development check passes its own fold and `exclude` (the lockbox), which
    removes those delivery days from targets, benchmarks and scarcity history and hides messages
    published during them. `gate_ci` adds a second interval (`ci_gate`) at that level for the gate.
    """
    s3, s4, s5, taus = cfg.stage3, cfg.stage4, cfg.stage5, cfg.benchmarks.quantiles
    end = end or s3.evaluation_end
    paths = selection.load_frozen(cfg)
    rows = features.load(cfg.data_dir / (features_file or features.FEATURES_FILE))
    base = walkforward.feature_names(rows)
    text = textfeat.load(cfg.data_dir / (text_file or textfeat.TEXT_FILE))
    text_names = sorted({k for v in text.values() for k in v})
    emb = embed.load(cfg.data_dir)
    items = textfeat.ops_items_for_extraction(cfg, end, exclude)
    # Placebo donors: every day with features (text-only days after a gap can donate too).
    days = sorted({r["delivery_date"] for r in rows} | {d for _, d in text})
    dts = {d: decision_time(d, cfg.decision.time, cfg.decision.lead_days) for d in days}
    pmap = placebo_map(days, s5.placebo.min_shift_days, s5.placebo.seed)
    k = s4.embedding.pca_components
    emb_names = [f"emb_{i}" for i in range(k)]
    con = connect()
    targets.hourly_view(con, cfg.data_dir, (exclude.start, exclude.end) if exclude else None)
    tgt = walkforward._targets(con, cfg, paths, end)
    bench = walkforward._bench(con, cfg)
    by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_key[r["key"]].append(r)
    params = (cfg.stage5b.lgbm if anchored else s3.lgbm).model_dump()
    variants = [*s5.variants, "placebo_ab"]
    preds: list[dict[str, Any]] = []
    importance: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for fold in fold_list or walkforward.folds(cfg, months, end, token):
        train_texts = [it for it in items if it["published_at"] < fold.train_cutoff]
        vecs = np.stack(
            [emb[embed.text_hash(it["text"])] for it in train_texts if embed.text_hash(it["text"]) in emb]
        )
        pca = embed.fit_pca(vecs, k, s3.seed)
        comps = embed.day_components(pca, emb, items, dts, s4.lookback_hours, s4.decay_hours)

        def mat(
            rs: Sequence[dict[str, Any]], key: str, variant: str, comps: dict[dt.date, list[float]] = comps
        ) -> tuple[models.Arr, list[str]]:
            names = list(base)
            if variant in VARIANTS_A:
                names += text_names
            if variant in VARIANTS_B:
                names += emb_names
            out = []
            for r in rs:
                d = r["delivery_date"]
                src = pmap.get(d) if variant == "placebo_ab" else d
                t = text.get((key, src), {}) if src else {}
                c = comps.get(src, [math.nan] * k) if src else [math.nan] * k
                v = [_f(r[n]) for n in base]
                if variant in VARIANTS_A:
                    v += [_f(t.get(n)) for n in text_names]
                if variant in VARIANTS_B:
                    v += [float(x) for x in c]
                out.append(v)
            return np.array(out, dtype=np.float64), names

        for p in paths:
            tr, te = walkforward._split(by_key[p.name], tgt[p.name], fold)
            mkt = {r["hour_start"]: _market(bench, p.name, r["hour_start"], taus) for r in tr + te}
            if anchored:  # the anchor must exist for every row used
                tr = [r for r in tr if mkt[r["hour_start"]] is not None]
                te = [r for r in te if mkt[r["hour_start"]] is not None]
            if not tr or not te:
                continue
            ytr = np.array([tgt[p.name][r["hour_start"]][0] for r in tr])
            out: dict[str, Any] = {}
            for v in variants:
                Xtr, names = mat(tr, p.name, v)
                Xte, _ = mat(te, p.name, v)
                predict: Any
                if anchored:
                    btr = np.array([mkt[r["hour_start"]] for r in tr])
                    bte = np.array([mkt[r["hour_start"]] for r in te])
                    am = models.AnchoredQuantile(taus, params, s3.seed, names).fit(Xtr, ytr, btr)
                    predict = lambda X, am=am, bte=bte: am.predict(X, bte)  # noqa: E731
                else:
                    qm = models.LgbmQuantile(taus, params, s3.seed, names).fit(Xtr, ytr)
                    predict = qm.predict
                out[v] = predict(Xte)
                out[f"tail_{v}"] = (
                    models.TwoPart(s3.tail_usd, params, s3.seed, names).fit(Xtr, ytr).predict(Xte)
                )
                if v == s5.augmented:
                    _importance(
                        importance[p.name],
                        predict,
                        Xte,
                        names,
                        te,
                        [tgt[p.name][r["hour_start"]][0] for r in te],
                        taus,
                        s5.permutation_seed,
                    )
            up, down = float((ytr >= s3.tail_usd).mean()), float((ytr <= -s3.tail_usd).mean())
            for i, r in enumerate(te):
                h = r["hour_start"]
                rec: dict[str, Any] = {
                    "kind": "dart",
                    "key": p.name,
                    "fold": fold.month,
                    "hour_start": h,
                    "delivery_date": r["delivery_date"],
                    "he": r["he"],
                    "y": tgt[p.name][h][0],
                    "tail_train_rate": {"p_up": up, "p_down": down},
                }
                for v in variants:
                    rec[v] = out[v][i].tolist()
                    rec[f"tail_{v}"] = {kk: float(x[i]) for kk, x in out[f"tail_{v}"].items()}
                for bn in ("rt_eq_da", "climatology"):
                    got = bench.get((p.name, h, bn))
                    rec[bn] = list(got[1]) if got else None
                rec["market_dist"] = mkt[h]
                preds.append(rec)
        for hub in cfg.scarcity.hubs:
            for label in sorted(x for x in tgt if x.startswith(f"{hub}:")):
                tr, te = walkforward._split(by_key[hub], tgt[label], fold)
                if not tr or not te:
                    continue
                ytr = np.array([tgt[label][r["hour_start"]][0] for r in tr])
                ps = {}
                for v in variants:
                    Xtr, names = mat(tr, hub, v)
                    Xte, _ = mat(te, hub, v)
                    ps[v] = (
                        models.LgbmBinary(params, s3.seed, names, s3.scarcity_monotone)
                        .fit(Xtr, ytr)
                        .predict(Xte)
                    )
                for i, r in enumerate(te):
                    h = r["hour_start"]
                    clim = bench.get((label, h, "climatology"))
                    preds.append(
                        {
                            "kind": "scarcity",
                            "key": label,
                            "fold": fold.month,
                            "hour_start": h,
                            "delivery_date": r["delivery_date"],
                            "y": tgt[label][h][0],
                            "climatology": clim[0] if clim else None,
                            **{v: float(ps[v][i]) for v in variants},
                        }
                    )
        log.info("ablation_fold_done", month=fold.month)
    scores = score(cfg, preds, variants, taus, gate_ci)
    scores["importance"] = {p: {g: sum(v) / len(v) for g, v in gs.items()} for p, gs in importance.items()}
    scores["tail_day_errors"] = tail_day_errors(cfg, preds, items, s5.augmented, taus)
    scores["g1"] = gate_g1(cfg, scores)
    scores["text_feature_names"] = text_names
    return scores


def _market(bench: dict[Any, Any], key: str, h: Any, taus: Sequence[float]) -> list[float] | None:
    """Market distribution for an hour: climatology quantiles re-centred so the median is 0."""
    got = bench.get((key, h, "climatology"))
    if not got:
        return None
    q = list(got[1])
    med = q[len(taus) // 2]
    return [x - med for x in q]


def _f(x: Any) -> float:
    return math.nan if x is None else float(x)


def _importance(
    acc: dict[str, list[float]],
    predict: Any,
    X: models.Arr,
    names: list[str],
    rows: Sequence[dict[str, Any]],
    y: Sequence[float],
    taus: Sequence[float],
    seed: int,
) -> None:
    """Increase in pinball when one feature group takes another test day's values (same hour)."""
    base = metrics.mean_pinball(list(y), predict(X).tolist(), taus)
    days = sorted({r["delivery_date"] for r in rows})
    rng = random.Random(seed)
    shuffled = days[:]
    rng.shuffle(shuffled)
    dmap = dict(zip(days, shuffled, strict=True))
    index = {(r["delivery_date"], r["he"], r["dst_flag"]): i for i, r in enumerate(rows)}
    src = [index.get((dmap[r["delivery_date"]], r["he"], r["dst_flag"]), i) for i, r in enumerate(rows)]
    for g in sorted({group_of(n) for n in names}):
        cols = [j for j, n in enumerate(names) if group_of(n) == g]
        Xp = X.copy()
        Xp[:, cols] = X[src][:, cols]
        acc[g].append(metrics.mean_pinball(list(y), predict(Xp).tolist(), taus) - base)


def _hour_losses(ps: Sequence[dict[str, Any]], m: str, taus: Sequence[float]) -> list[float]:
    return [
        sum(metrics.pinball(p["y"], q, t) for q, t in zip(p[m], taus, strict=True)) / len(taus) for p in ps
    ]


def score(
    cfg: Config,
    preds: Sequence[dict[str, Any]],
    variants: Sequence[str],
    taus: Sequence[float],
    gate_ci: float | None = None,
) -> dict[str, Any]:
    """Scores on hours where every variant and benchmark exists, with bootstrap CIs and DM tests."""
    bs, tail_usd = cfg.stage5.bootstrap, cfg.stage3.tail_usd
    lo, hi = taus.index(min(taus)), taus.index(max(taus))
    models_ = [*variants, "rt_eq_da", "market_dist", "climatology"]
    out: dict[str, Any] = {"dart": {}, "tail": {}, "scarcity": {}}
    dart = [p for p in preds if p["kind"] == "dart" and all(p.get(m) for m in models_)]
    for key in sorted({p["key"] for p in dart}):
        ps = sorted((p for p in dart if p["key"] == key), key=lambda p: p["hour_start"])
        dates = [p["delivery_date"] for p in ps]
        loss = {m: _hour_losses(ps, m, taus) for m in models_}
        day = {m: list(metrics.day_losses(dates, loss[m]).values()) for m in models_}
        big = {p["delivery_date"] for p in ps if abs(p["y"]) >= tail_usd}
        res: dict[str, Any] = {"hours": len(ps), "days": len(day["rt_eq_da"]), "large_move_days": len(big)}
        for m in models_:
            ys = [p["y"] for p in ps]
            res[m] = {
                "pinball": sum(loss[m]) / len(ps),
                "coverage_90": metrics.coverage(ys, [p[m][lo] for p in ps], [p[m][hi] for p in ps]),
            }
        for m in variants:
            for ref in ("rt_eq_da", "market_dist", "fundamentals"):
                if m == ref:
                    continue
                pt, a, b = metrics.block_bootstrap_skill(
                    day[m], day[ref], bs.reps, bs.block_days, bs.seed, bs.ci
                )
                dm, pv = metrics.diebold_mariano(day[m], day[ref], cfg.stage5.dm_lag_days)
                res[m][f"vs_{ref}"] = {"skill": pt, "ci": [a, b], "dm": dm, "p": pv}
                if gate_ci is not None:
                    _, ga, gb = metrics.block_bootstrap_skill(
                        day[m], day[ref], bs.reps, bs.block_days, bs.seed, gate_ci
                    )
                    res[m][f"vs_{ref}"]["ci_gate"] = [ga, gb]
            big_idx = [i for i, p in enumerate(ps) if p["delivery_date"] in big]
            res[m]["pinball_large_move_days"] = sum(loss[m][i] for i in big_idx) / max(len(big_idx), 1)
            res[m]["by_month"] = _skill_by(ps, loss, m, "fundamentals", lambda p: p["fold"])
            res[m]["by_hours"] = _skill_by(
                ps,
                loss,
                m,
                "fundamentals",
                lambda p: f"HE{(p['he'] - 1) // 6 * 6 + 1}-{(p['he'] - 1) // 6 * 6 + 6}",
            )
        out["dart"][key] = res
        t: dict[str, Any] = {}
        for side, sign in (("p_up", 1), ("p_down", -1)):
            ev = [float(sign * p["y"] >= tail_usd) for p in ps]
            ref_b = metrics.brier(ev, [p["tail_train_rate"][side] for p in ps])
            t[side] = {"events": int(sum(ev))}
            for v in variants:
                pr = [p[f"tail_{v}"][side] for p in ps]
                t[side][v] = {
                    "brier_skill": metrics.skill(metrics.brier(ev, pr), ref_b),
                    "pr_auc": metrics.average_precision(ev, pr),
                }
        out["tail"][key] = t
    sc = [p for p in preds if p["kind"] == "scarcity" and p["climatology"] is not None]
    for key in sorted({p["key"] for p in sc}):
        ps = [p for p in sc if p["key"] == key]
        ys = [p["y"] for p in ps]
        ref_b = metrics.brier(ys, [p["climatology"] for p in ps])
        out["scarcity"][key] = {
            "hours": len(ps),
            "events": int(sum(ys)),
            "clim_pr_auc": metrics.average_precision(ys, [p["climatology"] for p in ps]),
        }
        for v in variants:
            pr = [p[v] for p in ps]
            out["scarcity"][key][v] = {
                "brier_skill": metrics.skill(metrics.brier(ys, pr), ref_b),
                "pr_auc": metrics.average_precision(ys, pr),
            }
    return out


def _skill_by(
    ps: Sequence[dict[str, Any]], loss: dict[str, list[float]], m: str, ref: str, key: Any
) -> dict[str, float]:
    acc: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for i, p in enumerate(ps):
        g = key(p)
        acc[g][0] += loss[m][i]
        acc[g][1] += loss[ref][i]
    return {g: metrics.skill(a, b) for g, (a, b) in sorted(acc.items())}


def tail_day_errors(
    cfg: Config,
    preds: Sequence[dict[str, Any]],
    items: Sequence[dict[str, Any]],
    v: str,
    taus: Sequence[float],
    top: int = 10,
) -> list[dict[str, Any]]:
    """Worst large-move path-days for the augmented model, with the messages it could see."""
    tail_usd = cfg.stage3.tail_usd
    agg: dict[tuple[str, dt.date], dict[str, Any]] = {}
    mid = len(taus) // 2
    for p in preds:
        if p["kind"] != "dart" or not p.get(v):
            continue
        a = agg.setdefault((p["key"], p["delivery_date"]), {"loss": 0.0, "fund": 0.0, "ys": [], "med": []})
        a["loss"] += sum(metrics.pinball(p["y"], q, t) for q, t in zip(p[v], taus, strict=True)) / len(taus)
        a["fund"] += sum(
            metrics.pinball(p["y"], q, t) for q, t in zip(p["fundamentals"], taus, strict=True)
        ) / len(taus)
        a["ys"].append(p["y"])
        a["med"].append(p[v][mid])
    rows = [(k, a) for k, a in agg.items() if max(abs(y) for y in a["ys"]) >= tail_usd]
    rows.sort(key=lambda x: -x[1]["loss"])
    out = []
    for (key, d), a in rows[:top]:
        t = decision_time(d, cfg.decision.time, cfg.decision.lead_days)
        seen = [it["text"][:140] for it in items if t - dt.timedelta(hours=24) <= it["published_at"] < t]
        out.append(
            {
                "path": key,
                "date": str(d),
                "loss": a["loss"],
                "fundamentals_loss": a["fund"],
                "max_abs_dart": max(abs(y) for y in a["ys"]),
                "mean_dart": sum(a["ys"]) / len(a["ys"]),
                "mean_pred_median": sum(a["med"]) / len(a["med"]),
                "messages_before_decision": seen[:4],
            }
        )
    return out


def gate_g1(cfg: Config, s: dict[str, Any]) -> dict[str, Any]:
    """Apply the pre-registered gate."""
    g, aug = cfg.stage5.g1, cfg.stage5.augmented
    per = {}
    for p in g.core_paths:
        r = s["dart"].get(p)
        if not r:
            continue
        per[p] = {
            "beats_rt_eq_da": r[aug]["vs_rt_eq_da"]["ci"][0] > 0,
            "beats_market_dist": r[aug]["vs_market_dist"]["ci"][0] > 0,
            "text_gain": r[aug]["vs_fundamentals"]["ci"][0] > 0,
            "placebo_gain_vanishes": r["placebo_ab"]["vs_fundamentals"]["ci"][0] <= 0,
        }

    def count(k: str) -> int:
        return sum(v[k] for v in per.values())

    spec = count("beats_rt_eq_da") >= g.min_paths and count("placebo_gain_vanishes") >= g.min_paths
    strict = spec and count("beats_market_dist") >= g.min_paths and count("text_gain") >= g.min_paths
    return {
        "augmented": aug,
        "per_path": per,
        "spec_pass": spec,
        "strict_pass": strict,
        "counts": {
            k: count(k) for k in ("beats_rt_eq_da", "beats_market_dist", "text_gain", "placebo_gain_vanishes")
        },
    }


def gate_g1_prime(cfg: Config, s: dict[str, Any], gate_ci: float | None = None) -> dict[str, Any]:
    """Stage 5b gate: anchored plus_ab beats market_dist and anchored fundamentals; placebo gain vanishes.

    With `gate_ci` (a final-test look), the two "beats" conditions use the `ci_gate` interval at that
    level; the placebo condition always uses the standard interval, so a wider interval never
    makes it easier.
    """
    g = cfg.stage5.g1
    k = "ci" if gate_ci is None else "ci_gate"
    per = {}
    for p in g.core_paths:
        r = s["dart"].get(p)
        if not r:
            continue
        per[p] = {
            "beats_market_dist": r["plus_ab"]["vs_market_dist"][k][0] > 0,
            "text_gain": r["plus_ab"]["vs_fundamentals"][k][0] > 0,
            "placebo_gain_vanishes": r["placebo_ab"]["vs_fundamentals"]["ci"][0] <= 0,
        }
    counts = {
        k: sum(v[k] for v in per.values())
        for k in ("beats_market_dist", "text_gain", "placebo_gain_vanishes")
    }
    return {
        "per_path": per,
        "counts": counts,
        "gate_ci": gate_ci or cfg.stage5.bootstrap.ci,
        "pass": all(c >= g.min_paths for c in counts.values()),
    }


def log_trial(cfg: Config, s: dict[str, Any], kind: str = "stage5_ablation") -> str:
    """Record the ablation in the trial log."""
    head = {
        k: {m: v[m]["pinball"] for m in v if isinstance(v[m], dict) and "pinball" in v[m]}
        for k, v in s["dart"].items()
    }
    return trials.record(
        cfg.trial_log,
        kind,
        {
            "stage5": cfg.stage5.model_dump(mode="json"),
            "stage3": cfg.stage3.model_dump(mode="json"),
            "stage4": cfg.stage4.model_dump(mode="json"),
            "text_features": s["text_feature_names"],
        },
        {"pinball": head, "g1": s["g1"]},
    )


def dumps(s: dict[str, Any]) -> str:
    """JSON for the scores file."""
    return json.dumps(s, indent=1, default=str)


def report(cfg: Config, s: dict[str, Any], trial_id: str) -> str:
    """Markdown report of the ablation and gate G1."""
    variants = [*cfg.stage5.variants, "placebo_ab"]
    bs = cfg.stage5.bootstrap
    g = s["g1"]

    def ci(x: dict[str, Any]) -> str:
        return f"{x['skill']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]"

    L = [
        "# Stage 5: text ablation and gate G1",
        "",
        f"Folds, hyperparameters and seeds as Stage 3 (test {', '.join(cfg.stage3.test_months)}). Extractor: "
        f"`{cfg.stage4.extractor}`. CIs: {bs.ci:.0%} circular day-block bootstrap, {bs.block_days}-day blocks, "
        f"{bs.reps} draws. DM: Diebold-Mariano on daily loss, Newey-West lag {cfg.stage5.dm_lag_days}. "
        f"Gate fixed in config before this run. Trial `{trial_id}`.",
        "",
        "## Gate G1",
        "",
        f"Augmented variant: `{g['augmented']}`. Need at least {cfg.stage5.g1.min_paths} of "
        f"{len(cfg.stage5.g1.core_paths)} core paths.",
        "",
        "| core path | beats RT=DA | beats market_dist | text gain over fundamentals | placebo gain vanishes |",
        "|---|---|---|---|---|",
    ]
    for p, v in g["per_path"].items():
        L.append(
            f"| `{p}` | "
            + " | ".join(
                "yes" if v[k] else "no"
                for k in ("beats_rt_eq_da", "beats_market_dist", "text_gain", "placebo_gain_vanishes")
            )
            + " |"
        )
    L += [
        "",
        f"**G1 as written in the spec: {'PASS' if g['spec_pass'] else 'FAIL'}.** "
        f"**G1 strict: {'PASS' if g['strict_pass'] else 'FAIL'}.**",
        "",
        "## Pinball skill (point and CI)",
        "",
    ]
    for p, r in s["dart"].items():
        L += [
            f"### `{p}` ({r['days']} days, {r['hours']} hours, {r['large_move_days']} large-move days)",
            "",
            "| variant | pinball | vs fundamentals | DM p | vs market_dist | vs RT=DA | 90% cov | large-move-day pinball |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for v in variants:
            x = r[v]
            vf = x.get("vs_fundamentals")
            L.append(
                f"| {v} | {x['pinball']:.3f} | {ci(vf) if vf else '-'} | {vf['p']:.3f} |"
                if vf
                else f"| {v} | {x['pinball']:.3f} | - | - |"
            )
            L[-1] += (
                f" {ci(x['vs_market_dist'])} | {ci(x['vs_rt_eq_da'])} | {x['coverage_90']:.2f} |"
                f" {x['pinball_large_move_days']:.3f} |"
            )
        L.append(
            f"| market_dist | {r['market_dist']['pinball']:.3f} | | | | | {r['market_dist']['coverage_90']:.2f} | |"
        )
        aug = r[cfg.stage5.augmented]
        L += [
            "",
            f"{cfg.stage5.augmented} skill vs fundamentals by month: "
            + ", ".join(f"{k} {v:+.3f}" for k, v in aug["by_month"].items())
            + "; by hours: "
            + ", ".join(f"{k} {v:+.3f}" for k, v in aug["by_hours"].items()),
            "",
        ]
    L += [
        "## Grouped permutation importance (augmented; pinball increase when a group takes another day's "
        "values)",
        "",
        "| path | " + " | ".join(GROUPS) + " |",
        "|---|" + "---|" * len(GROUPS),
    ]
    for p, gs in s["importance"].items():
        L.append(f"| `{p}` | " + " | ".join(f"{gs.get(gname, math.nan):+.3f}" for gname in GROUPS) + " |")
    L += [
        "",
        "## Tail models (Brier skill vs training rate / PR-AUC)",
        "",
        "| path | side | events | " + " | ".join(variants) + " |",
        "|---|---|---|" + "---|" * len(variants),
    ]
    for p, t in s["tail"].items():
        for side, x in t.items():
            L.append(
                f"| `{p}` | {side} | {x['events']} | "
                + " | ".join(f"{x[v]['brier_skill']:+.3f} / {x[v]['pr_auc']:.3f}" for v in variants)
                + " |"
            )
    L += [
        "",
        "## Scarcity (Brier skill vs climatology / PR-AUC)",
        "",
        "| target | events | clim PR-AUC | " + " | ".join(variants) + " |",
        "|---|---|---|" + "---|" * len(variants),
    ]
    for k, x in s["scarcity"].items():
        L.append(
            f"| `{k}` | {x['events']} | {x['clim_pr_auc']:.3f} | "
            + " | ".join(f"{x[v]['brier_skill']:+.3f} / {x[v]['pr_auc']:.3f}" for v in variants)
            + " |"
        )
    L += ["", "## Worst large-move path-days for the augmented model", ""]
    for e in s["tail_day_errors"]:
        msgs = "; ".join(e["messages_before_decision"]) or "no messages in the 24 h before the decision"
        L.append(
            f"- {e['date']} `{e['path']}`: loss {e['loss']:.0f} (fundamentals {e['fundamentals_loss']:.0f}), "
            f"max |DART| ${e['max_abs_dart']:.0f}, mean DART ${e['mean_dart']:.1f} vs predicted median "
            f"${e['mean_pred_median']:.1f}. Messages: {msgs}"
        )
    return "\n".join(L) + "\n"


def report_5b(cfg: Config, s: dict[str, Any], trial_id: str, window: str) -> str:
    """Markdown report for the market-anchored rethink."""
    g = s["g1_prime"]
    variants = [*cfg.stage5.variants, "placebo_ab"]

    def ci(x: dict[str, Any]) -> str:
        return f"{x['skill']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]"

    L = [
        f"# Stage 5b: market-anchored models, {window}",
        "",
        "Every quantile model starts from the market distribution (climatology re-centred on zero) and learns only "
        f"the shift, with the damped settings fixed in `stage5b.lgbm`. Trial `{trial_id}`. Gate G1' fixed in config "
        "before any Stage 5b result.",
        "",
        "## Gate G1'",
        "",
        "| core path | beats market_dist | text gain over anchored fundamentals | placebo gain vanishes |",
        "|---|---|---|---|",
    ]
    for p, v in g["per_path"].items():
        L.append(
            f"| `{p}` | "
            + " | ".join(
                "yes" if v[k] else "no" for k in ("beats_market_dist", "text_gain", "placebo_gain_vanishes")
            )
            + " |"
        )
    L += [
        "",
        f"**G1': {'PASS' if g['pass'] else 'FAIL'}** (need {cfg.stage5.g1.min_paths} of "
        f"{len(cfg.stage5.g1.core_paths)} on each column; counts {g['counts']}). The two 'beats' columns "
        f"use {g.get('gate_ci', cfg.stage5.bootstrap.ci):.0%} intervals; the placebo column and the tables "
        f"below use {cfg.stage5.bootstrap.ci:.0%}.",
        "",
        "## Pinball skill",
        "",
    ]
    for p, r in s["dart"].items():
        L += [
            f"### `{p}` ({r['days']} days, {r['large_move_days']} large-move days)",
            "",
            "| variant | pinball | vs market_dist | vs fundamentals | DM p vs fundamentals | 90% cov |",
            "|---|---|---|---|---|---|",
        ]
        for v in variants:
            x = r[v]
            vf = x.get("vs_fundamentals")
            L.append(
                f"| {v} | {x['pinball']:.3f} | {ci(x['vs_market_dist'])} | {ci(vf) if vf else '-'} | "
                f"{vf['p']:.3f} |"
                if vf
                else f"| {v} | {x['pinball']:.3f} | {ci(x['vs_market_dist'])} | - | - |"
            )
            L[-1] += f" {x['coverage_90']:.2f} |"
        L.append(
            f"| market_dist | {r['market_dist']['pinball']:.3f} | | | | {r['market_dist']['coverage_90']:.2f} |"
        )
        L.append("")
    L += [
        "## Grouped permutation importance (plus_ab)",
        "",
        "| path | " + " | ".join(GROUPS) + " |",
        "|---|" + "---|" * len(GROUPS),
    ]
    for p, gs in s["importance"].items():
        L.append(f"| `{p}` | " + " | ".join(f"{gs.get(gname, math.nan):+.3f}" for gname in GROUPS) + " |")
    return "\n".join(L) + "\n"
