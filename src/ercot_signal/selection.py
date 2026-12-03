"""Path selection on the training window only, and the frozen path list it produces.

The rules are fixed in config before results are seen:
1. eligible = coverage >= min_coverage, >= min_large_move_days separate days with an hour of
   |DART| >= large_move_usd, and >= min_constraint_link of large-move hours explained by one of
   the path's three most over-represented binding constraints;
2. core paths: the MVP path, then eligible hub/zone candidates in order of DART variance,
   skipping any whose |corr(DART)| with a kept path exceeds cluster_corr, up to max_core_paths;
3. resource-node path: West-like nodes (DA basis to the sink correlates >= min_west_corr with
   HB_WEST->HB_NORTH), ranked by DART variance; the first `shortlist` eligible ones are
   shortlisted and the first of those not clustered with a core path is kept.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import duckdb
import yaml

from . import benchmarks, metrics, targets, trials
from .config import Config, PathSpec
from .db import connect
from .timeutil import hours_of_day

RN_SCREEN = 25  # resource nodes examined in full, in variance order


class FrozenError(RuntimeError):
    """The path list is frozen; refuse to change it silently."""


@dataclass
class PathStats:
    """Training-window description of one candidate path."""

    path: str
    kind: str
    hours: int
    coverage: float
    dart_mean: float
    dart_std: float
    dart_var: float
    abs_dart_mean: float
    abs_dart_p99: float
    large_move_days: int
    large_move_hours: int
    constraint_link: float
    dart_std_ex_top_day: float = math.nan
    top_day: str = ""
    top_constraints: list[tuple[str, int, float]] = field(default_factory=list)
    west_corr: float | None = None
    eligible: bool = False
    reasons: list[str] = field(default_factory=list)


def _train_sql(cfg: Config) -> str:
    tr = cfg.stage2.train
    return f"delivery_date BETWEEN DATE '{tr.start}' AND DATE '{tr.end}'"


def train_days(cfg: Config) -> list[dt.date]:
    """Delivery days in the training window; refuses any overlap with the lockbox."""
    tr, lb = cfg.stage2.train, cfg.lockbox
    if tr.end >= lb.start and tr.start <= lb.end:
        raise ValueError("training window overlaps the lockbox")
    if tr.start < cfg.study_start:
        raise ValueError("training window starts before the study window")
    return [tr.start + dt.timedelta(days=i) for i in range((tr.end - tr.start).days + 1)]


def expected_hours(days: list[dt.date]) -> int:
    """Operating hours in the given CPT days."""
    return sum(len(hours_of_day(d)) for d in days)


def _rows(con: duckdb.DuckDBPyConnection, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    cur = con.execute(sql, params or [])
    cols = [c[0] for c in cur.description or []]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def register_binding(con: duckdb.DuckDBPyConnection, data_dir: Path, cfg: Config) -> None:
    """Table `binding(constraint_name, hour_start)`: constraint binding in SCED or DAM that hour."""
    tr = cfg.stage2.train
    lo = f"(DATE '{tr.start}'::TIMESTAMP AT TIME ZONE 'America/Chicago')"
    hi = f"(DATE '{tr.end + dt.timedelta(days=1)}'::TIMESTAMP AT TIME ZONE 'America/Chicago')"
    parts = [
        f"""SELECT split_part(location, '|', 1) AS constraint_name,
              date_trunc('hour', valid_start) AS hour_start
            FROM {targets._scan(data_dir, src)}
            WHERE series = 'shadow_price' AND value > 0 AND valid_start >= {lo} AND valid_start < {hi}"""
        for src in ("sced_shadow", "dam_shadow")
    ]
    union = " UNION ALL ".join(parts)
    con.execute(f"CREATE OR REPLACE TABLE binding AS SELECT DISTINCT * FROM ({union})")


def describe(
    con: duckdb.DuckDBPyConnection, cfg: Config, path: PathSpec, kind: str, n_expected: int
) -> PathStats:
    """Training statistics for a path already in `path_hours`."""
    s2 = cfg.stage2
    tr = _train_sql(cfg)
    r = _rows(
        con,
        f"""
      SELECT count(*) AS hours, avg(dart) AS m, stddev_samp(dart) AS sd, var_samp(dart) AS v,
        avg(abs(dart)) AS am, quantile_cont(abs(dart), 0.99) AS p99,
        count(DISTINCT delivery_date) FILTER (WHERE abs(dart) >= {s2.large_move_usd}) AS lmd,
        count(*) FILTER (WHERE abs(dart) >= {s2.large_move_usd}) AS lmh
      FROM path_hours WHERE path = '{path.name}' AND complete AND {tr}""",
    )[0]
    cons = _rows(
        con,
        f"""
      WITH L AS (SELECT hour_start FROM path_hours
                 WHERE path = '{path.name}' AND complete AND {tr} AND abs(dart) >= {s2.large_move_usd}),
      A AS (SELECT hour_start FROM path_hours WHERE path = '{path.name}' AND complete AND {tr}),
      nl AS (SELECT count(*) AS n FROM L), na AS (SELECT count(*) AS n FROM A)
      SELECT b.constraint_name AS c, count(*) FILTER (WHERE L.hour_start IS NOT NULL) AS n_l,
        count(*) AS n_a, (SELECT n FROM nl) AS tot_l, (SELECT n FROM na) AS tot_a
      FROM binding b JOIN A USING (hour_start) LEFT JOIN L USING (hour_start)
      GROUP BY 1""",
    )
    top: list[tuple[str, int, float]] = []
    for c in cons:
        if c["n_l"] < 5 or not c["tot_l"]:
            continue
        lift = (c["n_l"] / c["tot_l"]) / (c["n_a"] / c["tot_a"])
        if lift >= 1.5:
            top.append((c["c"], int(c["n_l"]), round(lift, 2)))
    top = sorted(top, key=lambda t: -t[1])[:3]
    link = 0.0
    if top and r["lmh"]:
        names = ",".join("'" + t[0].replace("'", "''") + "'" for t in top)
        hit = _rows(
            con,
            f"""
          SELECT count(DISTINCT p.hour_start) AS n FROM path_hours p JOIN binding b USING (hour_start)
          WHERE p.path = '{path.name}' AND p.complete AND {tr.replace("delivery_date", "p.delivery_date")}
            AND abs(p.dart) >= {s2.large_move_usd} AND b.constraint_name IN ({names})""",
        )[0]["n"]
        link = hit / r["lmh"]
    ex = _rows(
        con,
        f"""
      WITH p AS (SELECT * FROM path_hours WHERE path = '{path.name}' AND complete AND {tr}),
      w AS (SELECT arg_max(delivery_date, abs(dart)) AS d FROM p)
      SELECT (SELECT d FROM w) AS d, stddev_samp(dart) AS sd FROM p
      WHERE delivery_date <> (SELECT d FROM w)""",
    )[0]
    st = PathStats(
        path=path.name,
        kind=kind,
        hours=int(r["hours"]),
        coverage=r["hours"] / n_expected,
        dart_mean=_f(r["m"]),
        dart_std=_f(r["sd"]),
        dart_var=_f(r["v"]),
        abs_dart_mean=_f(r["am"]),
        abs_dart_p99=_f(r["p99"]),
        large_move_days=int(r["lmd"]),
        large_move_hours=int(r["lmh"]),
        constraint_link=link,
        top_constraints=top,
        dart_std_ex_top_day=_f(ex["sd"]),
        top_day=str(ex["d"]),
    )
    if st.coverage < s2.min_coverage:
        st.reasons.append(f"coverage {st.coverage:.3f} < {s2.min_coverage}")
    if st.large_move_days < s2.min_large_move_days:
        st.reasons.append(f"{st.large_move_days} large-move days < {s2.min_large_move_days}")
    if st.constraint_link < s2.min_constraint_link:
        st.reasons.append(f"constraint link {st.constraint_link:.2f} < {s2.min_constraint_link}")
    st.eligible = not st.reasons
    return st


def _f(x: Any) -> float:
    return math.nan if x is None else float(x)


def screen_resource_nodes(
    con: duckdb.DuckDBPyConnection, cfg: Config, n_expected: int
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """West-like resource nodes with full history, highest DART variance first (train only)."""
    rn = cfg.stage2.resource_nodes
    ref = rn.west_reference
    tr = _train_sql(cfg)
    rows = _rows(
        con,
        f"""
      WITH h AS (SELECT * FROM hourly WHERE {tr}),
      ref AS (SELECT s.hour_start, k.da_final - s.da_final AS r FROM h s JOIN h k USING (hour_start)
              WHERE s.location = '{ref.source}' AND k.location = '{ref.sink}'),
      snk AS (SELECT hour_start, da_final, rt_final, rt_intervals FROM h WHERE location = '{rn.sink}')
      SELECT n.location,
        corr(snk.da_final - n.da_final, ref.r) AS west_corr,
        count(*) FILTER (WHERE n.rt_intervals = 4 AND snk.rt_intervals = 4
                         AND n.da_final IS NOT NULL AND snk.da_final IS NOT NULL) AS complete_hours,
        var_samp((snk.rt_final - n.rt_final) - (snk.da_final - n.da_final))
          FILTER (WHERE n.rt_intervals = 4 AND snk.rt_intervals = 4) AS dart_var
      FROM h n JOIN snk USING (hour_start) JOIN ref USING (hour_start)
      WHERE n.location NOT LIKE 'HB\\_%' ESCAPE '\\' AND n.location NOT LIKE 'LZ\\_%' ESCAPE '\\'
      GROUP BY 1""",
    )
    counts = {"resource_nodes": len(rows)}
    for r in rows:
        r["coverage"] = r["complete_hours"] / n_expected
    west = [r for r in rows if r["west_corr"] is not None and r["west_corr"] >= rn.min_west_corr]
    counts["west_like"] = len(west)
    full = [r for r in west if r["coverage"] >= cfg.stage2.min_coverage]
    counts["west_like_full_history"] = len(full)
    full.sort(key=lambda r: -(r["dart_var"] or 0))
    return full, counts


def correlations(
    con: duckdb.DuckDBPyConnection, cfg: Config, names: list[str]
) -> dict[tuple[str, str], float]:
    """Pairwise Pearson correlation of hourly DART over common complete train hours."""
    tr = _train_sql(cfg)
    out: dict[tuple[str, str], float] = {}
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            c = con.execute(
                f"""
              SELECT corr(x.dart, y.dart) FROM path_hours x JOIN path_hours y USING (hour_start)
              WHERE x.path = ? AND y.path = ? AND x.complete AND y.complete
                AND {tr.replace("delivery_date", "x.delivery_date")}""",
                [a, b],
            ).fetchall()[0][0]
            out[(a, b)] = out[(b, a)] = _f(c)
    return out


def _max_corr(name: str, kept: list[str], corr: dict[tuple[str, str], float]) -> float:
    return max((abs(corr[(name, k)]) for k in kept), default=0.0)


@dataclass
class Selection:
    """Outcome of the selection run."""

    core: list[str]
    resource_node: str | None
    stats: list[PathStats]
    corr: dict[str, float]
    screen_counts: dict[str, int]
    rn_screened: list[dict[str, Any]]
    notes: list[str]
    benchmark_scores: dict[str, Any] = field(default_factory=dict)

    def chosen(self) -> list[str]:
        """Core paths then the resource-node path."""
        return self.core + ([self.resource_node] if self.resource_node else [])


def run(cfg: Config) -> tuple[Selection, duckdb.DuckDBPyConnection]:
    """Compute everything on the training window and apply the selection rules."""
    s2 = cfg.stage2
    days = train_days(cfg)
    n_exp = expected_hours(days)
    con = connect()
    targets.hourly_view(con, cfg.data_dir)
    register_binding(con, cfg.data_dir, cfg)
    rn_full, counts = screen_resource_nodes(con, cfg, n_exp)
    rn_paths = [PathSpec(source=r["location"], sink=s2.resource_nodes.sink) for r in rn_full[:RN_SCREEN]]
    hub_paths = list(s2.candidates)
    if s2.mvp_path not in hub_paths:
        hub_paths.insert(0, s2.mvp_path)
    targets.register_paths(con, hub_paths + rn_paths)
    west_corr = {f"{r['location']}->{s2.resource_nodes.sink}": r["west_corr"] for r in rn_full}
    stats = [describe(con, cfg, p, "hub/zone", n_exp) for p in hub_paths]
    rn_stats = []
    for p in rn_paths:
        st = describe(con, cfg, p, "resource node", n_exp)
        st.west_corr = west_corr[p.name]
        rn_stats.append(st)
    notes: list[str] = []
    by_name = {s.path: s for s in stats + rn_stats}

    compared = [s.path for s in stats + rn_stats if s.eligible or s.path == s2.mvp_path.name]
    corr = correlations(con, cfg, compared)
    mvp = by_name[s2.mvp_path.name]
    if not mvp.eligible:
        notes.append(f"MVP path {mvp.path} kept although not eligible: {'; '.join(mvp.reasons)}")
    core = [mvp.path]
    for s in sorted((s for s in stats if s.eligible and s.path != mvp.path), key=lambda s: -s.dart_var):
        if len(core) >= s2.max_core_paths:
            break
        mc = _max_corr(s.path, core, corr)
        if mc > s2.cluster_corr:
            notes.append(f"{s.path} dropped: |corr| {mc:.2f} with a kept path")
            continue
        core.append(s.path)

    shortlist = [s for s in rn_stats if s.eligible]
    shortlist = _decluster(shortlist, corr, s2.cluster_corr)[: s2.resource_nodes.shortlist]
    rn_pick: str | None = None
    for s in shortlist:
        if _max_corr(s.path, core, corr) <= s2.cluster_corr:
            rn_pick = s.path
            break
    if rn_pick is None and shortlist:
        rn_pick = shortlist[0].path
        notes.append(f"resource-node path {rn_pick} correlates above {s2.cluster_corr} with a core path")
    if rn_pick is None:
        notes.append("no eligible resource-node path")
    sel = Selection(
        core=core,
        resource_node=rn_pick,
        stats=stats + rn_stats,
        corr={f"{a} | {b}": v for (a, b), v in corr.items() if a < b},
        screen_counts=counts,
        rn_screened=rn_full[:RN_SCREEN],
        notes=notes,
    )
    sel.benchmark_scores = score_benchmarks(con, cfg, [by_name[n] for n in sel.chosen()], days)
    return sel, con


def _decluster(cands: list[PathStats], corr: dict[tuple[str, str], float], limit: float) -> list[PathStats]:
    kept: list[PathStats] = []
    for s in cands:  # already in variance order
        if all(abs(corr[(s.path, k.path)]) <= limit for k in kept):
            kept.append(s)
    return kept


def score_benchmarks(
    con: duckdb.DuckDBPyConnection, cfg: Config, chosen: list[PathStats], days: list[dt.date]
) -> dict[str, Any]:
    """Score the three DART benchmarks and the scarcity base rates on train days."""
    b = cfg.benchmarks
    taus = b.quantiles
    targets.register_decisions(con, days, cfg.decision.time, cfg.decision.lead_days)
    con.execute(
        "CREATE OR REPLACE TABLE path_hours AS SELECT * FROM path_hours WHERE path IN ("
        + ",".join(f"'{s.path}'" for s in chosen)
        + ")"
    )
    benchmarks.register_series_from_paths(con, str(cfg.study_start))
    benchmarks.build(con, taus, b.climatology_min_days, b.fallback_window_days, include_rt_eq_da=True)
    out: dict[str, Any] = {"dart": {}, "scarcity": {}}
    lo_i, hi_i = taus.index(min(taus)), taus.index(max(taus))
    for s in chosen:
        rows = _rows(
            con,
            """
          WITH common AS (SELECT hour_start FROM bench WHERE key = ? GROUP BY 1 HAVING count(*) = 3)
          SELECT b.name, s.value AS y, b.q FROM bench b JOIN series s USING (key, hour_start)
          JOIN common USING (hour_start) WHERE b.key = ?""",
            [s.path, s.path],
        )
        res: dict[str, Any] = {}
        for name in ("rt_eq_da", "persistence", "climatology"):
            rs = [r for r in rows if r["name"] == name]
            ys = [r["y"] for r in rs]
            qs = [r["q"] for r in rs]
            res[name] = {
                "hours": len(rs),
                "pinball": metrics.mean_pinball(ys, qs, taus),
                "coverage_90": metrics.coverage(ys, [q[lo_i] for q in qs], [q[hi_i] for q in qs]),
            }
        ref = res["rt_eq_da"]["pinball"]
        for v in res.values():
            v["pinball_skill_vs_rt_eq_da"] = metrics.skill(v["pinball"], ref)
        out["dart"][s.path] = res
    sc = cfg.scarcity
    targets.register_scarcity(
        con, sc.hubs, sc.thresholds_usd, sc.percentile, sc.percentile_window_days, cfg.study_start
    )
    benchmarks.register_series_from_scarcity(con, str(cfg.study_start))
    benchmarks.build(con, taus, b.climatology_min_days, b.fallback_window_days, include_rt_eq_da=False)
    keys = [r["key"] for r in _rows(con, "SELECT DISTINCT key FROM series ORDER BY 1")]
    for k in keys:
        rows = _rows(
            con,
            """
          WITH common AS (SELECT hour_start FROM bench WHERE key = ? GROUP BY 1 HAVING count(*) = 2)
          SELECT b.name, s.value AS y, b.mean AS p FROM bench b JOIN series s USING (key, hour_start)
          JOIN common USING (hour_start) WHERE b.key = ?""",
            [k, k],
        )
        res = {"hours": len(rows) // 2}
        ys_c = [r["y"] for r in rows if r["name"] == "climatology"]
        res["events"] = int(sum(ys_c))
        res["base_rate"] = sum(ys_c) / len(ys_c) if ys_c else math.nan
        for name in ("climatology", "persistence"):
            rs = [r for r in rows if r["name"] == name]
            ys, ps = [r["y"] for r in rs], [r["p"] for r in rs]
            res[f"{name}_brier"] = metrics.brier(ys, ps)
            res[f"{name}_pr_auc"] = metrics.average_precision(ys, ps)
        res["persistence_brier_skill_vs_climatology"] = metrics.skill(
            res["persistence_brier"], res["climatology_brier"]
        )
        out["scarcity"][k] = res
    return out


def freeze(cfg: Config, sel: Selection, *, force: bool = False) -> Path:
    """Write the frozen path list; refuses to replace a frozen list unless forced."""
    path = cfg.stage2.frozen_paths_file
    if path.exists() and yaml.safe_load(path.read_text()).get("frozen") and not force:
        raise FrozenError(f"{path} is frozen; pass --force to replace it (this is logged)")
    s2 = cfg.stage2
    spec = {
        "frozen": True,
        "frozen_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "train": {"start": str(s2.train.start), "end": str(s2.train.end)},
        "rules": s2.model_dump(mode="json", exclude={"frozen_paths_file"}),
        "core": [_split(p) for p in sel.core],
        "resource_node": _split(sel.resource_node) if sel.resource_node else None,
    }
    spec["hash"] = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:16]
    path.write_text(
        "# Frozen by `ercot-signal select-paths`. Do not edit by hand.\n"
        + yaml.safe_dump(spec, sort_keys=False)
    )
    return path


def _split(name: str) -> dict[str, str]:
    a, b = name.split("->")
    return {"source": a, "sink": b}


def load_frozen(cfg: Config) -> list[PathSpec]:
    """Frozen core paths followed by the resource-node path."""
    spec = yaml.safe_load(cfg.stage2.frozen_paths_file.read_text())
    paths = [PathSpec(**p) for p in spec["core"]]
    if spec.get("resource_node"):
        paths.append(PathSpec(**spec["resource_node"]))
    return paths


def log_trial(cfg: Config, sel: Selection) -> str:
    """Record the selection run in the trial log."""
    return trials.record(
        cfg.trial_log,
        "path_selection",
        {
            "stage2": cfg.stage2.model_dump(mode="json"),
            "scarcity": cfg.scarcity.model_dump(mode="json"),
            "benchmarks": cfg.benchmarks.model_dump(mode="json"),
            "decision": cfg.decision.model_dump(),
        },
        {
            "core": sel.core,
            "resource_node": sel.resource_node,
            "evaluated": [asdict(s) for s in sel.stats],
            "notes": sel.notes,
        },
    )


def report(sel: Selection, cfg: Config) -> str:
    """Markdown report of every candidate evaluated."""
    s2 = cfg.stage2
    L: list[str] = [
        "# Stage 2 path selection (training window only)",
        "",
        f"Train delivery days {s2.train.start} to {s2.train.end}. Lockbox {cfg.lockbox.start} to "
        f"{cfg.lockbox.end} untouched. Generated {dt.datetime.now(dt.UTC):%Y-%m-%d %H:%M} UTC.",
        "",
        "DART = RT spread - DA spread, spread = sink - source, hourly RT = mean of four 15-minute SPPs.",
        "",
        "## Result",
        "",
        "Core paths: " + ", ".join(f"`{p}`" for p in sel.core),
        f"Resource-node path: `{sel.resource_node}`",
        "",
    ]
    L += [f"- {n}" for n in sel.notes] + [""]
    L += [
        "## Every candidate evaluated",
        "",
        "| path | kind | coverage | DART mean | DART sd | sd without largest day (date) | mean abs DART |"
        " p99 abs DART | large-move days | large-move hours | constraint link | eligible | why not |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in sel.stats:
        L.append(
            f"| `{s.path}` | {s.kind} | {s.coverage:.4f} | {s.dart_mean:.2f} | {s.dart_std:.1f} | "
            f"{s.dart_std_ex_top_day:.1f} ({s.top_day}) | "
            f"{s.abs_dart_mean:.2f} | {s.abs_dart_p99:.0f} | {s.large_move_days} | {s.large_move_hours} | "
            f"{s.constraint_link:.2f} | {'yes' if s.eligible else 'no'} | {'; '.join(s.reasons)} |"
        )
    L += [
        "",
        "## Constraints over-represented in large-move hours",
        "",
        "Top three by count among constraints with lift >= 1.5 (binding in SCED or DAM that hour).",
        "",
    ]
    for s in sel.stats:
        if s.path in sel.chosen():
            cs = "; ".join(f"`{c}` ({n} h, lift {lift})" for c, n, lift in s.top_constraints) or "none"
            L.append(f"- `{s.path}`: {cs}")
    L += ["", "## DART correlations (train, common complete hours)", ""]
    L += [f"- {k}: {v:.2f}" for k, v in sorted(sel.corr.items()) if not math.isnan(v)]
    c = sel.screen_counts
    L += [
        "",
        "## Resource-node screen",
        "",
        f"{c['resource_nodes']} resource nodes; {c['west_like']} West-like (DA basis corr >= "
        f"{s2.resource_nodes.min_west_corr}); {c['west_like_full_history']} with coverage >= "
        f"{s2.min_coverage}. "
        f"The {RN_SCREEN} with the highest DART variance were evaluated in full (table above).",
        "",
    ]
    L += _benchmark_md(sel.benchmark_scores, cfg)
    return "\n".join(L) + "\n"


def _benchmark_md(b: dict[str, Any], cfg: Config) -> list[str]:
    L = [
        "## Benchmarks on the training window",
        "",
        "Hours where all three benchmarks exist (climatology needs "
        f"{cfg.benchmarks.climatology_min_days} known days). Pinball averaged over "
        f"{cfg.benchmarks.quantiles}; coverage is of the q05-q95 band.",
        "",
        "| path | benchmark | hours | pinball | skill vs RT=DA | 90% coverage |",
        "|---|---|---|---|---|---|",
    ]
    for path, res in b.get("dart", {}).items():
        for name, v in res.items():
            L.append(
                f"| `{path}` | {name} | {v['hours']} | {v['pinball']:.3f} | "
                f"{v['pinball_skill_vs_rt_eq_da']:.3f} | {v['coverage_90']:.3f} |"
            )
    L += [
        "",
        "Scarcity labels (climatology = hour x month base rate; persistence = same hour on the "
        "latest known day):",
        "",
        "| target | hours | events | base rate | Brier clim | Brier persist | PR-AUC clim | PR-AUC persist |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for k, v in b.get("scarcity", {}).items():
        L.append(
            f"| `{k}` | {v['hours']} | {v['events']} | {v['base_rate']:.3f} | "
            f"{v['climatology_brier']:.4f} | {v['persistence_brier']:.4f} | "
            f"{v['climatology_pr_auc']:.3f} | {v['persistence_pr_auc']:.3f} |"
        )
    return [*L, ""]
