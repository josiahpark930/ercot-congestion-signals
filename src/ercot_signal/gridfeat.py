"""Part A additions: Market Notices and ERCOT's RUC constraint studies, point-in-time, per key-day.

RUC (NP5-755 hourly from 2026-04-30, NP5-753 weekly from 2026-10-30; NaN before): only the latest
run published before the decision counts, so constraints a later run dropped never linger.
* hruc_*: the latest hourly run (it covers the rest of D-1); wruc_*: the latest weekly run's rows
  for the delivery day itself.
Market Notices: keyword classes written from the Dec-Apr training notices only (rare: a handful of
GTC, constraint-management and SCED-data notices in five months).
Zones: RUC stations and notice place names are matched to the zones of price nodes (training-window
DA basis map); a constraint counts for a key if either end lies in the key's zones.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from collections.abc import Sequence
from typing import Any

from . import rules
from .asof import AsOf
from .features import Key
from .timeutil import CPT, hours_of_day

RUC_FEATURES = (
    "hruc_n",
    "hruc_zone_n",
    "hruc_violation_mw",
    "wruc_d_n",
    "wruc_d_zone_n",
    "wruc_d_violation_mw",
)
NOTICE_FEATURES = (
    "ntc_gtc_14d",
    "ntc_gtc_zone_14d",
    "ntc_cmp_14d",
    "ntc_cmp_zone_14d",
    "ntc_sced_issue_7d",
    "ntc_effective_near_d",
)
NOTICE_CLASSES = {
    "gtc": r"\bGTCs?\b|Generic Transmission Constraint|Generic Limit",
    "cmp": r"Constraint Management Plan|\bCMPs?\b|\bEAPs?\b|Extended Action Plan|Mitigation Plan|\bRAS\b|"
    r"Remedial Action",
    # Narrowed after the training months showed a bare "SCED" match firing on 80% of days.
    "sced": r"Shift Factor|irresolvable|Price Correction",
}
EXTRA_PLACES = [(r"\bvalley\b|rio hondo|lobo|nelson ?sharpe", "South")]
DATE = re.compile(
    r"(January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+(\d{1,2}),?\s+(\d{4})"
)


def station_zone(station: str, node_zones: dict[str, str]) -> str | None:
    """Zone of a substation code, from price nodes named after it (None if unknown or ambiguous)."""
    if not station:
        return None
    zs = {z for n, z in node_zones.items() if n == station or n.startswith(station + "_")}
    return zs.pop() if len(zs) == 1 else None


def _latest_run(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not rows:
        return []
    last = max(r["published_at"] for r in rows)
    return [r for r in rows if r["published_at"] == last]


def _constraints(rows: list[dict[str, Any]], node_zones: dict[str, str]) -> dict[str, tuple[float, set[str]]]:
    """location -> (max violation MW, zones of its stations)."""
    out: dict[str, tuple[float, set[str]]] = {}
    for r in rows:
        parts = r["location"].split("|")
        zones = {z for s in parts[2:4] if (z := station_zone(s, node_zones))}
        v = float(r["value"] or 0.0)
        prev = out.get(r["location"], (0.0, zones))
        out[r["location"]] = (max(prev[0], v), zones)
    return out


def ruc_features(
    a: AsOf,
    t: dt.datetime,
    day: dt.date,
    node_zones: dict[str, str],
    keys: Sequence[Key],
    path_zones: dict[str, list[str]],
) -> dict[str, dict[str, float]]:
    """Per key: counts and violation of constraints in the latest hourly and weekly RUC runs."""
    hours = hours_of_day(day)
    lo = t - dt.timedelta(days=1)
    h_rows = _latest_run(
        a.values(
            "ruc_constraints_hourly", series="violated_mw", valid_from=lo, valid_to=t + dt.timedelta(days=1)
        )
    )
    w_all = a.values(
        "ruc_constraints_weekly",
        series="violated_mw",
        valid_from=hours[0],
        valid_to=hours[-1] + dt.timedelta(hours=1),
    )
    w_rows = _latest_run(w_all)
    hc, wc = _constraints(h_rows, node_zones), _constraints(w_rows, node_zones)
    out = {}
    for k in keys:
        zs = set(path_zones.get(k.name, []))
        f: dict[str, float] = {}
        for pre, cons, have in (("hruc", hc, bool(h_rows)), ("wruc_d", wc, bool(w_rows))):
            if not have:
                f.update({f"{pre}_n": math.nan, f"{pre}_zone_n": math.nan, f"{pre}_violation_mw": math.nan})
                continue
            f[f"{pre}_n"] = float(len(cons))
            f[f"{pre}_zone_n"] = float(sum(bool(z & zs) for _, z in cons.values()))
            f[f"{pre}_violation_mw"] = sum(v for v, _ in cons.values())
        out[k.name] = f
    return out


def notice_zone(text: str, node_zones: dict[str, str]) -> set[str]:
    """Zones named in a notice: place names, plus station codes that match price nodes."""
    zones = set()
    for pat, z in [*rules.ZONE_RULES, *EXTRA_PLACES]:
        if z not in ("systemwide",) and re.search(pat, text, re.IGNORECASE):
            zones.add(z)
    for tok in set(re.findall(r"\b[A-Z][A-Z0-9]{3,}\b", text)):
        if sz := station_zone(tok, node_zones):
            zones.add(sz)
    return zones


def notice_features(
    a: AsOf,
    t: dt.datetime,
    day: dt.date,
    node_zones: dict[str, str],
    keys: Sequence[Key],
    path_zones: dict[str, list[str]],
) -> dict[str, dict[str, float]]:
    """Per key: recent GTC / constraint-management / SCED-data notices, and any taking effect near D."""
    items = a.items("market_notices", published_from=t - dt.timedelta(days=14))
    parsed = []
    for it in items:
        text = it["text"]
        cls = {c for c, pat in NOTICE_CLASSES.items() if re.search(pat, text, re.IGNORECASE)}
        if not cls:
            continue
        attrs = json.loads(it["attrs"])
        dates = []
        for m, d_, y in DATE.findall(attrs.get("days_affected") or ""):
            try:
                dates.append(dt.datetime.strptime(f"{m} {d_} {y}", "%B %d %Y").date())
            except ValueError:
                continue
        age_d = (t - it["published_at"]).total_seconds() / 86400
        parsed.append((cls, notice_zone(text, node_zones), age_d, dates))
    out = {}
    for k in keys:
        zs = set(path_zones.get(k.name, []))
        out[k.name] = {
            "ntc_gtc_14d": float(sum("gtc" in c for c, _, _, _ in parsed)),
            "ntc_gtc_zone_14d": float(sum("gtc" in c and bool(z & zs) for c, z, _, _ in parsed)),
            "ntc_cmp_14d": float(sum("cmp" in c for c, _, _, _ in parsed)),
            "ntc_cmp_zone_14d": float(sum("cmp" in c and bool(z & zs) for c, z, _, _ in parsed)),
            "ntc_sced_issue_7d": float(sum("sced" in c and age <= 7 for c, _, age, _ in parsed)),
            "ntc_effective_near_d": float(
                sum(
                    bool(c & {"gtc", "cmp"}) and any(0 <= (day - x).days <= 7 for x in ds)
                    for c, _, _, ds in parsed
                )
            ),
        }
    return out


def local_day(ts: dt.datetime) -> dt.date:
    """CPT calendar date of a timestamp."""
    return ts.astimezone(CPT).date()
