"""Gold set: ~100 Operations Messages from the training window, labelled by a person, to score Part A.

`sample` writes a CSV with empty answer columns plus instructions. `score` compares filled labels with
the cached LLM extractions (never calls the model). Sampling is stratified: every rare message type
is included, the rest are drawn at random with a fixed seed.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

from . import extract, rules
from .asof import AsOf
from .config import Config
from .timeutil import CPT, decision_time

FIELDS = ["category", "equipment_type", "voltage_kv", "outage_type", "zone", "severity", "novelty"]


def _allowed() -> dict[str, list[str]]:
    return {
        "category": [c.value for c in extract.Category],
        "equipment_type": [c.value for c in extract.Equipment],
        "outage_type": [c.value for c in extract.OutageType],
        "zone": [c.value for c in extract.Zone],
        "novelty": [c.value for c in extract.Novelty],
    }


def sample(cfg: Config, paths: list[str], out_csv: Path) -> int:
    """Write the labelling sheet; refuses to overwrite one that already has answers."""
    if out_csv.exists() and any(r.get("category") for r in csv.DictReader(out_csv.open())):
        raise FileExistsError(f"{out_csv} already has labels")
    tr = cfg.stage2.train
    t = decision_time(tr.end + dt.timedelta(days=1), cfg.decision.time, cfg.decision.lead_days)
    items = [
        it
        for it in AsOf(cfg.data_dir, t).items("ops_messages")
        if tr.start <= it["published_at"].astimezone(CPT).date() <= tr.end
    ]
    by_text: dict[tuple[str, str], dict[str, Any]] = {}
    for it in items:
        mt = json.loads(it["attrs"]).get("type", "")
        by_text.setdefault((it["text"], mt), it)
    groups: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for k in sorted(by_text):
        groups[k[1]].append(k)
    rng = random.Random(cfg.stage4.gold.seed)
    pick: list[tuple[str, str]] = []
    for mt, ks in groups.items():
        if mt != "Operational Information":
            pick += ks[:10] if len(ks) <= 10 else rng.sample(ks, 10)
    rest = groups.get("Operational Information", [])
    pick += rng.sample(rest, min(len(rest), max(cfg.stage4.gold.n - len(pick), 0)))
    rng.shuffle(pick)
    cols = [
        "gold_id",
        "published_cpt",
        "msg_type",
        "text",
        *FIELDS,
        *[f"relevance {p}" for p in paths],
        "notes",
    ]
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for i, (text, mt) in enumerate(pick, 1):
            p = by_text[(text, mt)]["published_at"].astimezone(CPT)
            w.writerow({"gold_id": i, "published_cpt": f"{p:%Y-%m-%d %H:%M}", "msg_type": mt, "text": text})
    return len(pick)


def instructions(paths: list[str]) -> str:
    """Markdown labelling guide."""
    a = _allowed()
    lines = [
        "# Gold-set labelling guide",
        "",
        "Fill one row per message in `gold_set_to_label.csv`, judging **only that message**. Please label",
        "from your own reading, without looking at `src/ercot_signal/rules.py` or any extractor output, so",
        "the gold set stays independent. Leave nothing blank except `voltage_kv` (blank = not stated) and",
        "`notes`. `congestion_action` = ERCOT manual actions, unsolved contingencies, IROLs, RAS changes,",
        "pre-posturing and Transmission Watches.",
        "",
    ]
    for k in ("category", "equipment_type", "outage_type", "zone", "novelty"):
        lines.append(f"- **{k}**: one of `" + "`, `".join(a[k]) + "`")
    lines += [
        "- **voltage_kv**: number if stated (345, 138, ...), else blank",
        "- **severity**: 0 (routine) to 10 (emergency load shed), for real-time grid stress",
        "- **relevance <path>**: 0 none, 1 weak, 2 moderate, 3 strong, for real-time congestion on that path",
        "",
        "Paths: " + ", ".join(paths),
        "",
        "Zones: West = Permian/Midland/Odessa; FarWest = far west Texas; Panhandle; North = DFW and north;",
        "Houston; South = San Antonio/Austin/south Texas; Coast; systemwide = whole ERCOT;",
        "unknown = not stated.",
    ]
    return "\n".join(lines) + "\n"


def score(cfg: Config, labelled_csv: Path, paths: list[str]) -> dict[str, Any]:
    """Agreement of cached extractions with the labels (only rows that have both)."""
    rows = [r for r in csv.DictReader(labelled_csv.open()) if r.get("category")]
    hits: dict[str, list[float]] = defaultdict(list)
    missing = 0
    for r in rows:
        e = rules.lookup(cfg, r["text"], r["msg_type"])
        if e is None:
            missing += 1
            continue
        for f in ("category", "equipment_type", "outage_type", "zone", "novelty"):
            hits[f].append(float(getattr(e, f).value == r[f].strip()))
        v = r["voltage_kv"].strip()
        hits["voltage_kv"].append(float((int(v) if v else None) == e.voltage_kv))
        hits["severity_abs_error"].append(abs(e.severity - int(r["severity"])))
        for p in paths:
            lab = r.get(f"relevance {p}", "").strip()
            got = next((x.relevance for x in e.path_relevance if x.path == p), 0)
            if lab:
                hits["relevance_abs_error"].append(abs(got - int(lab)))
    out: dict[str, Any] = {"labelled": len(rows), "not_extracted": missing}
    for k, v in hits.items():
        out[k] = sum(v) / len(v) if v else None
    return out
