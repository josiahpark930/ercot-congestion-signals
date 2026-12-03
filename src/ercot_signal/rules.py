"""Rule-based Part A: fills the same `Extraction` form as the LLM, for free and fully repeatably.

Rules were written from Operations Messages in the Stage 2 training window only (Dec 2025 - Apr
2026), which are highly templated. Each rule is a keyword or pattern; the first matching category
rule wins. Version string `rules-v1` takes the place of the prompt version.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from . import extract
from .config import Config
from .extract import Extraction, PathRelevance

VERSION = "rules-v1"
CANCEL = "ERCOT has cancelled the following notice:"

# (category, base severity, pattern) - first match wins, case-insensitive.
CATEGORY_RULES: list[tuple[str, int, str]] = [
    ("routine_report", 0, r"no sudden loss of generation"),
    ("emergency", 8, r"\bemergency\b(?! base points| release| deployment)|\bEEA\b|load shed"),
    ("conservation_appeal", 6, r"\bconserv"),
    ("congestion_action", 6, r"\bIROL\b"),
    ("congestion_action", 5, r"transmission watch"),
    ("congestion_action", 4, r"manual action|unsolved contingency|post contingency overload|congestion"),
    ("congestion_action", 3, r"pre-?postur|\bRAS\b"),
    ("market_or_systems", 5, r"failure of the SCED"),
    ("market_or_systems", 3, r"VSAT|TSAT|Transient Security|RTCA"),
    (
        "market_or_systems",
        1,
        r"failover|MIS posting|cutover|control center|price correction|prices under "
        r"investigation|issue with the|has been resolved|Emergency Base Points",
    ),
    ("dc_tie", 3, r"DC Tie Curtailment|DCTCN"),
    ("dc_tie", 2, r"DC[ _]Tie|\bDC_[A-Z]\b"),
    ("ancillary_deployment", 4, r"non-?spin has been deployed|CM-ASM-NOTF|Verbal Dispatch|deployed MW"),
    ("ancillary_deployment", 1, r"recalled"),
    ("generation_outage", 2, r"sudden loss of generation occurred|loss of generation"),
    ("capacity_or_reserves", 5, r"reserve|capacity shortage|\bRUC\b"),
    (
        "weather",
        2,
        r"weather|geomagnetic|\bGMD\b|space weather|wildfire|hurricane|tropical|heat|freez|winter",
    ),
]
# Message-type bumps (ERCOT's own escalation ladder) for weather and system notices.
TYPE_SEVERITY = {"OCN": 2, "Advisory": 3, "Watch": 5, "Alert": 6, "Emergency Notice": 8}

# Place -> zone, earliest mention in the text wins.
ZONE_RULES: list[tuple[str, str]] = [
    (r"far west", "FarWest"),
    (r"west texas|westex|permian|midland|odessa|abilene|taylor county|eskota", "West"),
    (r"panhandle", "Panhandle"),
    (r"houston", "Houston"),
    (r"south coastal|coastal|corpus christi|\bcoast\b", "Coast"),
    (
        r"san antonio|south texas|southwest texas|south central|central texas|kendall county|kinney county|"
        r"del rio|duval|webb county|laredo|railroad|\bDC_R\b|\bDC_L\b|\bDC_S\b|eagle pass",
        "South",
    ),
    (r"\bDC_N\b|\bDC_E\b|north dc tie|east\) dc tie|dallas|fort worth|\bDFW\b|north texas", "North"),
    (r"ercot region|system-?wide|sudden loss of generation|frequency declined", "systemwide"),
]
EQUIPMENT_RULES: list[tuple[str, str]] = [
    (r"DC[ _]Tie|\bDC_[A-Z]\b", "dc_tie"),
    (r"autotransformer", "autotransformer"),
    (r"transformer", "transformer"),
    (r"\bbreaker", "breaker"),
    (r"substation", "substation"),
    (r"\bline\b|\bkv outage", "line"),
    (r"loss of generation|\bunit\b|commitment", "generator"),
]
ROUTINE = r"no sudden loss of generation"
UPDATE = r"^cancelled\b|recalled|has been resolved|Completion Time \d|Disabled|cutover is complete"
STRESS = {"emergency", "conservation_appeal", "capacity_or_reserves"}


def _first(rules: Sequence[tuple[str, str]], text: str, default: str) -> str:
    best: tuple[int, str] | None = None
    for pat, val in rules:
        m = re.search(pat, text, re.IGNORECASE)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), val)
    return best[1] if best else default


def extract_rules(
    text: str, msg_type: str, paths: Sequence[str], path_zones: dict[str, list[str]]
) -> Extraction:
    """Fill the extraction form from keyword rules."""
    cancelled = text.startswith(CANCEL)
    body = text[len(CANCEL) :].strip() if cancelled else text
    while body.startswith(CANCEL):  # "cancelled the following notice: cancelled the following notice: ..."
        body = body[len(CANCEL) :].strip()
    category, severity = "other", 1
    for cat, sev, pat in CATEGORY_RULES:
        if re.search(pat, body, re.IGNORECASE):
            category, severity = cat, sev
            break
    if category in ("weather", "congestion_action", "capacity_or_reserves"):
        severity = max(severity, TYPE_SEVERITY.get(msg_type, 0))
    if re.search(r"K-?[89]\b", body) and category == "weather":
        severity = max(severity, 3)
    zone = _first(ZONE_RULES, body, "unknown")
    if zone == "unknown" and category in (
        "weather",
        "ancillary_deployment",
        "market_or_systems",
        "capacity_or_reserves",
        "emergency",
        "conservation_appeal",
    ):
        zone = "systemwide"
    equipment = _first(EQUIPMENT_RULES, body, "none")
    kv = re.search(r"(\d{2,3})\s*kv\b", body, re.IGNORECASE)
    if re.search(r"forced outage|unplanned", body, re.IGNORECASE):
        outage = "forced"
    elif re.search(r"planned outage|maintenance|planned \d+\s*kv outage", body, re.IGNORECASE):
        outage = "planned"
    elif re.search(r"outage|derated|unavailable", body, re.IGNORECASE):
        outage = "unknown"
    else:
        outage = "none"
    if cancelled or re.search(UPDATE, body, re.IGNORECASE):
        novelty, severity = "update", min(severity, 1)
    elif re.search(ROUTINE, body, re.IGNORECASE):
        novelty = "routine"
    else:
        novelty = "new"
    rel = []
    for p in paths:
        zs = set(path_zones.get(p, []))
        if novelty == "update" or category in ("routine_report", "other"):
            r, why = 0, "update, routine or unclassified"
        elif zone in zs and category in ("congestion_action", "emergency"):
            r, why = 3, f"{category} in {zone}, a zone this path is exposed to"
        elif zone in zs:
            r, why = 2, f"{category} in {zone}, a zone this path is exposed to"
        elif category in STRESS or (zone == "systemwide" and severity >= 3):
            r, why = 1, f"system-wide {category}"
        else:
            r, why = 0, f"{category} in {zone}, outside this path's zones"
        rel.append(PathRelevance(path=p, relevance=r, rationale=f"rule: {why}"))
    return Extraction.model_validate(
        {
            "category": category,
            "equipment_type": equipment,
            "voltage_kv": int(kv.group(1)) if kv else None,
            "outage_type": outage,
            "zone": zone,
            "path_relevance": rel,
            "severity": severity,
            "novelty": novelty,
        }
    )


def lookup(cfg: Config, text: str, msg_type: str) -> Extraction | None:
    """The configured extractor's answer: rules (computed now) or the LLM cache (None if not run)."""
    if cfg.stage4.extractor == "rules":
        return extract_rules(text, msg_type, list(cfg.stage4.path_zones), cfg.stage4.path_zones)
    return extract.cached(cfg.data_dir, cfg.stage4.llm, text, msg_type)
