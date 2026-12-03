"""Daily briefing for one delivery day: market benchmark ranges and what was newly published.

Everything is as of the decision time (09:40 CPT on D-1), or as of now if that is earlier, read only
through `AsOf` and the hourly price view, the same way the features are built. It contains no DART forecast,
because none has passed a gate. The one model output is the constraint-binding side project's frozen
model (passed its screen, confirmation registered for Mar-May 2027): shown here, scored only there.

Lockbox delivery days stay out of every price history and its publications stay hidden, as in the
final test's development check, so reading the briefing never reveals lockbox outcomes.

Not part of the final test (`final.model_modules` does not include it), so it can change between looks.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from . import gridfeat, log, rules, selection, targets, textfeat
from .asof import AsOf
from .config import Config, PathSpec
from .db import connect
from .timeutil import CPT, decision_time, hour_map

OUT_DIR = Path("reports/briefings")
BLOCKS = ((1, 6), (7, 12), (13, 18), (19, 24))
MIN_SCARCITY_DAYS = 14  # fewer days of same-month history than this: no rate shown
NOTE = (
    "Benchmarks and published information, plus one side-project forecast (constraint binding) that "
    "passed its screen but is not yet confirmed. No DART forecast is shown: none has passed a gate. "
    "Not trading advice."
)


def market_ranges(
    cfg: Config, paths: list[PathSpec], delivery: dt.date, as_of: dt.datetime
) -> dict[str, dict[int, dict[str, Any]]]:
    """Per path and hour ending: market_dist quantiles (climatology re-centred on 0) and the
    climatology median, from first-published DART known before `as_of` (lockbox days excluded).

    Same rule as the benchmark: same hour ending and calendar month with at least `min_days` days,
    else the trailing `fallback_window_days`.
    """
    b = cfg.benchmarks
    con = connect()
    targets.hourly_view(con, cfg.data_dir, (cfg.lockbox.start, cfg.lockbox.end))
    targets.register_paths(con, paths)
    lo = delivery - dt.timedelta(days=b.fallback_window_days)
    rows = con.execute(
        """SELECT path, delivery_date, he, dart_first FROM path_hours
           WHERE complete AND dart_first IS NOT NULL AND delivery_date < ? AND known_at < ?
             AND (month(delivery_date) = ? OR delivery_date >= ?)""",
        [delivery, as_of, delivery.month, lo],
    ).fetchall()
    month: dict[tuple[str, int], list[tuple[dt.date, float]]] = defaultdict(list)
    window: dict[tuple[str, int], list[tuple[dt.date, float]]] = defaultdict(list)
    for p, d, he, v in rows:
        if d.month == delivery.month:
            month[(p, he)].append((d, v))
        if d >= lo:
            window[(p, he)].append((d, v))
    taus = b.quantiles
    out: dict[str, dict[int, dict[str, Any]]] = {}
    for p in paths:
        out[p.name] = {}
        for he, _, _ in hour_map(delivery):
            hist = month[(p.name, he)]
            src = "month"
            if len({d for d, _ in hist}) < b.climatology_min_days:
                hist, src = window[(p.name, he)], "trailing"
            days = len({d for d, _ in hist})
            if days < b.climatology_min_days:
                continue
            q = np.quantile([v for _, v in hist], taus)
            med = float(q[taus.index(0.5)])
            out[p.name][he] = {"q": [float(x) - med for x in q], "median": med, "days": days, "from": src}
    return out


def scarcity_rates(cfg: Config, delivery: dt.date, as_of: dt.datetime) -> dict[str, dict[str, Any]]:
    """Per hub and threshold: share of same-month hours with first-published RT - DA above it."""
    sc = cfg.scarcity
    con = connect()
    targets.hourly_view(con, cfg.data_dir, (cfg.lockbox.start, cfg.lockbox.end))
    out: dict[str, dict[str, Any]] = {}
    for hub in sc.hubs:
        for x in sc.thresholds_usd:
            r = con.execute(
                f"""SELECT he, avg(CAST(rt_first - da_first > {x} AS DOUBLE)) AS rate, count(*) AS n
                    FROM hourly WHERE location = ? AND rt_intervals = 4 AND da_first IS NOT NULL
                      AND delivery_date < ? AND month(delivery_date) = ? AND rt_known_at < ?
                    GROUP BY he""",
                [hub, delivery, delivery.month, as_of],
            ).fetchall()
            n = sum(c for _, _, c in r)
            if n < MIN_SCARCITY_DAYS * 24:
                continue
            peak = max(r, key=lambda z: z[1])
            out[f"{hub} RT-DA > ${x:g}"] = {
                "hourly_rate": sum(rate * c for _, rate, c in r) / n,
                "peak_he": int(peak[0]),
                "peak_rate": float(peak[1]),
                "hours": int(n),
            }
    return out


def _paths_for(zones: set[str], path_zones: dict[str, list[str]]) -> list[str]:
    return [p for p, zs in path_zones.items() if zones & set(zs) and "->" in p]


def published(cfg: Config, delivery: dt.date, as_of: dt.datetime) -> dict[str, Any]:
    """What was newly published in the 24 hours before `as_of`, matched to path zones."""
    a = AsOf(cfg.data_dir, as_of, cfg.text_gaps, cfg.lockbox.window())
    since = as_of - dt.timedelta(hours=24)
    zmap = json.loads((cfg.data_dir / textfeat.ZONES_FILE).read_text())
    res_zones, node_zones = zmap["zones"], zmap["nodes"]
    pz = cfg.stage4.path_zones
    ops = []
    for it in a.items("ops_messages", published_from=since):
        mt = json.loads(it["attrs"]).get("type", "")
        e = rules.lookup(cfg, it["text"], mt)
        zone = e.zone.value if e else "unknown"
        ops.append(
            {
                "at": it["published_at"],
                "type": mt,
                "category": e.category.value if e else "?",
                "severity": e.severity if e else None,
                "zone": zone,
                "paths": _paths_for({zone}, pz),
                "text": it["text"],
            }
        )
    notices = []
    for it in a.items("market_notices", published_from=since):
        text = it["text"]
        cls = sorted(c for c, pat in gridfeat.NOTICE_CLASSES.items() if re.search(pat, text, re.IGNORECASE))
        zones = gridfeat.notice_zone(text, node_zones)
        notices.append(
            {
                "at": it["published_at"],
                "title": text.splitlines()[0],
                "classes": cls,
                "days_affected": json.loads(it["attrs"]).get("days_affected") or "",
                "paths": _paths_for(zones, pz),
            }
        )
    ruc = {}
    for name, source, lo, hi in (
        ("hourly", "ruc_constraints_hourly", as_of - dt.timedelta(days=1), as_of + dt.timedelta(days=1)),
        ("weekly", "ruc_constraints_weekly", *_day_bounds(delivery)),
    ):
        rows = gridfeat._latest_run(a.values(source, series="violated_mw", valid_from=lo, valid_to=hi))
        cons = gridfeat._constraints(rows, node_zones)
        top = sorted(cons.items(), key=lambda kv: -kv[1][0])
        ruc[name] = {
            "run": rows[0]["published_at"] if rows else None,
            "n": len(cons),
            "top": [
                {"constraint": loc, "violation_mw": v, "zones": sorted(z), "paths": _paths_for(z, pz)}
                for loc, (v, z) in top[:8]
            ],
        }
    first_seen: dict[str, dt.datetime] = {}
    for v in a.items("outages", all_vintages=True):
        if v["item_id"] not in first_seen or v["published_at"] < first_seen[v["item_id"]]:
            first_seen[v["item_id"]] = v["published_at"]
    new_out = []
    for it in a.items("outages"):
        if first_seen.get(it["item_id"], it["published_at"]) < since:
            continue
        at = json.loads(it["attrs"])
        zone = res_zones.get(at.get("Resource Name") or "", "unknown")
        new_out.append(
            {
                "resource": at.get("Resource Name") or "?",
                "fuel": at.get("Fuel Type") or "?",
                "mw": float(at.get("Effective MW Reduction Due to Outage") or 0.0),
                "type": at.get("Outage Type") or "",
                "zone": zone,
                "paths": _paths_for({zone}, pz),
            }
        )
    new_out.sort(key=lambda o: -o["mw"])
    return {"ops": ops, "notices": notices, "ruc": ruc, "outages": new_out}


def _day_bounds(day: dt.date) -> tuple[dt.datetime, dt.datetime]:
    hm = hour_map(day)
    return hm[0][2], hm[-1][2] + dt.timedelta(hours=1)


def _local(t: dt.datetime | None) -> str:
    return "-" if t is None else f"{t.astimezone(CPT):%b %d %H:%M} CPT"


def render(cfg: Config, delivery: dt.date, as_of: dt.datetime, data: dict[str, Any]) -> str:
    """Markdown briefing."""
    taus = cfg.benchmarks.quantiles
    lo, hi = taus.index(min(taus)), taus.index(max(taus))
    q25, q75 = taus.index(0.25), taus.index(0.75)
    decision = decision_time(delivery, cfg.decision.time, cfg.decision.lead_days)
    L = [
        f"# Briefing for delivery {delivery:%a %b %d, %Y}",
        "",
        f"As of {_local(as_of)} (decision time {_local(decision)}). {NOTE}",
        "",
        "## Market ranges by path (DART, $/MWh)",
        "",
        "The market benchmark: historical first-published DART for the same hour ending and month, "
        "re-centred so the middle is RT = DA. The ranges show how far RT usually lands from DA; "
        "'typical DART' is the uncentred historical median.",
        "",
    ]
    for p, hours in data["ranges"].items():
        L += [f"### `{p}`", ""]
        if not hours:
            L += [
                f"Not enough history outside the lockbox yet (needs {cfg.benchmarks.climatology_min_days} "
                "days of the same month or the trailing window).",
                "",
            ]
            continue
        L += [
            f"| hours | {min(taus):.0%}-{max(taus):.0%} range | 25-75% range | typical DART | history |",
            "|---|---|---|---|---|",
        ]
        for a, b in BLOCKS:
            hs = [v for he, v in hours.items() if a <= he <= b]
            if not hs:
                continue

            def m(i: int, hs: list[dict[str, Any]] = hs) -> float:
                return float(sum(h["q"][i] for h in hs) / len(hs))

            med = sum(h["median"] for h in hs) / len(hs)
            src = hs[0]["from"]
            L.append(
                f"| HE{a}-{b} | {m(lo):+.1f} to {m(hi):+.1f} | {m(q25):+.1f} to {m(q75):+.1f} | {med:+.1f} |"
                f" {min(h['days'] for h in hs)}+ days ({'same month' if src == 'month' else 'trailing'}) |"
            )
        L.append("")
    L += ["## Scarcity base rates (same month, first-published prices)", ""]
    if data["scarcity"]:
        L += [
            "| event | share of hours | highest hour | its share | hours of history |",
            "|---|---|---|---|---|",
        ]
        for k, v in data["scarcity"].items():
            L.append(
                f"| {k} | {v['hourly_rate']:.1%} | HE{v['peak_he']} | {v['peak_rate']:.1%} | {v['hours']} |"
            )
    else:
        L.append(
            f"Not enough history outside the lockbox for this month yet (needs {MIN_SCARCITY_DAYS} days)."
        )
    L += ["", "## Will these constraints bind in real time? (side project, frozen model)", ""]
    con = data.get("constraints")
    if con is None:
        L.append("Not available.")
    elif "error" in con:
        L.append(f"Not available: {con['error']}")
    else:
        L += [
            f"Probability that SCED binds the constraint at least once on the delivery day, from the "
            f"model trained once on {con['trained_on']} (registration `{con['registration_hash']}`). "
            "It beat each constraint's recent 7-day rate in the May-Aug 2026 screen; the registered "
            "confirmation runs on Mar-May 2027. Lockbox days count as unknown in the history.",
            "",
            "| constraint | model | recent 7-day rate | days since last bound |",
            "|---|---|---|---|",
        ]
        for r in sorted(con["rows"], key=lambda r: -r["model"]):
            rec = "-" if math.isnan(r["recent"]) else f"{r['recent']:.0%}"
            ds = "31+" if r["days_since_bound"] >= 32 else f"{r['days_since_bound']:.0f}"
            L.append(f"| `{r['constraint']}` | {r['model']:.0%} | {rec} | {ds} |")
    pub = data["published"]
    L += ["", "## Published in the last 24 hours", "", f"### Operations Messages ({len(pub['ops'])})", ""]
    for o in pub["ops"]:
        sev = "" if o["severity"] is None else f", severity {o['severity']}"
        paths = f" — near {', '.join(f'`{p}`' for p in o['paths'])}" if o["paths"] else ""
        head = f"- {_local(o['at'])} **{o['type']}** ({o['category']}{sev}, {o['zone']}){paths}"
        L.append(f"{head}: {o['text'][:200]}")
    L += ["", f"### Market Notices ({len(pub['notices'])})", ""]
    for n in pub["notices"]:
        tags = f" [{', '.join(n['classes'])}]" if n["classes"] else ""
        eff = f" Effective: {n['days_affected']}." if n["days_affected"] else ""
        paths = f" Near {', '.join(f'`{p}`' for p in n['paths'])}." if n["paths"] else ""
        L.append(f"- {_local(n['at'])}{tags} {n['title']}.{eff}{paths}")
    for name, label in (
        ("hourly", "latest hourly RUC study"),
        ("weekly", "latest weekly RUC study, delivery day"),
    ):
        r = pub["ruc"][name]
        L += ["", f"### Constraints in the {label} ({r['n']}, run {_local(r['run'])})", ""]
        for c in r["top"]:
            paths = f" — near {', '.join(f'`{p}`' for p in c['paths'])}" if c["paths"] else ""
            L.append(f"- `{c['constraint']}`: {c['violation_mw']:.0f} MW violated{paths}")
    outs = pub["outages"]
    L += [
        "",
        f"### New outages ({len(outs)}, {sum(o['mw'] for o in outs):,.0f} MW reduction)",
        "",
    ]
    for o in outs[:12]:
        paths = f" — near {', '.join(f'`{p}`' for p in o['paths'])}" if o["paths"] else ""
        L.append(f"- {o['resource']} ({o['fuel']}, {o['zone']}, {o['type']}): {o['mw']:.0f} MW{paths}")
    return "\n".join(L) + "\n"


def _constraints(cfg: Config, delivery: dt.date) -> dict[str, Any]:
    """The frozen constraint model's forecast; a failure is reported in the briefing, not raised."""
    from . import constraints

    try:
        return constraints.live(cfg, delivery)
    except Exception as e:  # the rest of the briefing must still be written
        log.info("briefing_constraints_failed", error=f"{type(e).__name__}: {e}")
        return {"error": f"{type(e).__name__}: {e}"}


def build(cfg: Config, delivery: dt.date, now: dt.datetime | None = None, out_dir: Path = OUT_DIR) -> Path:
    """Write the briefing for `delivery` and return its path."""
    if cfg.lockbox.start <= delivery <= cfg.lockbox.end:
        raise ValueError("no briefings for lockbox days")
    now = now or dt.datetime.now(dt.UTC)
    as_of = min(now, decision_time(delivery, cfg.decision.time, cfg.decision.lead_days))
    paths = selection.load_frozen(cfg)
    data = {
        "ranges": market_ranges(cfg, paths, delivery, as_of),
        "scarcity": scarcity_rates(cfg, delivery, as_of),
        "published": published(cfg, delivery, as_of),
        "constraints": _constraints(cfg, delivery),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{delivery}.md"
    out.write_text(render(cfg, delivery, as_of, data))
    log.info("briefing_written", path=str(out), as_of=as_of.isoformat())
    return out
