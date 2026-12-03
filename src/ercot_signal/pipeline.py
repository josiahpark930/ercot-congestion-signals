"""Ingestion steps: list, date availability, download, normalise, capture text."""

from __future__ import annotations

import datetime as dt
import io
import re
import time
import zipfile
from collections import defaultdict
from pathlib import Path

import httpx

from . import log
from .catalog import Catalog, Doc
from .client import BulkLimit, ErcotClient, ErcotError
from .config import Config
from .normalise import ITEM_PARSERS, ParseError, normalise_items, normalise_values, parse_ops, write_items
from .timeutil import CPT, UTC, local_to_utc


def posted_utc(naive_iso: str, name: str) -> dt.datetime:
    """Archive post times are naive CPT; `_xhr` in the name marks the repeated fall hour."""
    return local_to_utc(dt.datetime.fromisoformat(naive_iso), repeated="_xhr" in name)


def sync_listings(cat: Catalog, client: ErcotClient, cfg: Config, now: dt.datetime) -> None:
    """Register documents for every source, then date them. All listings precede dating."""
    for name, src in cfg.sources.items():
        last = cat.last_posted(src.emil_id)
        start = dt.datetime.combine(cfg.listing_start, dt.time())
        if last:
            back = dt.datetime.fromisoformat(last).astimezone(CPT).replace(tzinfo=None) - dt.timedelta(days=3)
            start = max(start, back)
        end = now.astimezone(CPT).replace(tzinfo=None, microsecond=0) + dt.timedelta(minutes=5)
        rows = [
            (a["docId"], src.emil_id, a["friendlyName"], posted_utc(a["postDatetime"], a["friendlyName"]))
            for a in client.list_docs(src.emil_id, start, end)
        ]
        log.info("listed", source=name, docs=len(rows), new=cat.add_docs(rows))
    lifted = cat.assign_availability(cfg.max_plausible_lift_hours)
    log.info("availability", lifted=lifted)


def wanted(docs: list[Doc], name_regex: str | None) -> list[Doc]:
    """Keep documents whose name matches."""
    return [d for d in docs if name_regex is None or re.search(name_regex, d.name)]


def fetch(cat: Catalog, client: ErcotClient, cfg: Config) -> None:
    """Download every wanted document not yet held."""
    for name, src in cfg.sources.items():
        todo = wanted(cat.unfetched(src.emil_id), src.name_regex)
        size = cfg.http.bulk_docs
        while todo:
            ids = [d.doc_id for d in todo[:size]]
            try:
                body = client.bulk(src.emil_id, ids)
            except BulkLimit as e:
                if not 0 < e.limit < size:
                    raise
                log.info("bulk_limit", source=name, limit=e.limit)
                size = e.limit
                continue
            todo = todo[size:]
            at = dt.datetime.now(UTC)
            members: dict[int, str] = {}
            for m in zipfile.ZipFile(io.BytesIO(body)).namelist():
                members[int(m.split("/")[-1].split(".", 1)[0])] = m
            sha = cat.put_raw(name, body, f"archive/{src.emil_id}/download", at, ".zip")
            cat.mark_fetched({d: members[d] for d in ids if d in members}, sha, at)
            missing = [d for d in ids if d not in members]
            log.info("fetched", source=name, docs=len(ids), bytes=len(body), missing=len(missing))
            if missing:
                raise ErcotError(f"{name}: bulk response lacked {len(missing)} documents, e.g. {missing[:3]}")


def normalise(cat: Catalog, cfg: Config, per_part: int = 400) -> dict[str, int]:
    """Normalise every fetched document once. Returns rows written per source."""
    totals: dict[str, int] = defaultdict(int)
    for name, src in cfg.sources.items():
        if src.parser == "raw_only":
            continue
        groups: dict[str, list[Doc]] = defaultdict(list)
        for d in wanted(cat.unnormalised(src.emil_id), src.name_regex):
            groups[(d.published_at or "")[:7]].append(d)
        for month in sorted(groups):
            docs = sorted(groups[month], key=lambda d: (d.sha or "", d.doc_id))
            for i in range(0, len(docs), per_part):
                chunk = docs[i : i + per_part]
                t0 = time.monotonic()
                if src.parser in ITEM_PARSERS:
                    part, n = normalise_items(cat, name, chunk, cat.root / "items")
                else:
                    part, n = normalise_values(cat, name, src, chunk, cat.root / "vintage")
                cat.mark_normalised([d.doc_id for d in chunk], part)
                totals[name] += n
                log.info("normalised", source=name, month=month, rows=n, secs=round(time.monotonic() - t0, 1))
    return dict(totals)


def rebuild(cat: Catalog, cfg: Config, target: str, stamp: str) -> None:
    """Set a normalised source aside (never deleted) so it can be regenerated from raw."""
    emils = [s.emil_id for n, s in cfg.sources.items() if (s.target or n) == target]
    if not emils:
        raise ValueError(f"unknown source {target}")
    for kind in ("vintage", "items"):
        old = cat.root / kind / f"source={target}"
        if old.exists():
            dest = cat.root / "superseded" / stamp / kind / old.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            old.rename(dest)
    cat.reset_normalised(emils)


def capture_ops(cat: Catalog, cfg: Config, now: dt.datetime, http: httpx.Client | None = None) -> int:
    """Archive and parse the current and previous month's Operations Messages pages."""
    http = http or httpx.Client(timeout=60, headers={"User-Agent": "python-httpx"})
    local = now.astimezone(CPT)
    prev = local.replace(day=1) - dt.timedelta(days=1)
    total = 0
    for m in (prev, local):
        url = f"{cfg.ops_pages}?m={m.month:02d}&y={m.year}"
        from .notices import _get

        r = _get(http, url, time.sleep)
        r.raise_for_status()
        total += store_ops(cat, r.content, url, now)
    return total


def store_ops(cat: Catalog, body: bytes, url: str, fetched_at: dt.datetime) -> int:
    """Store one page's bytes, then its messages and statuses."""
    msgs, statuses = parse_ops(body, fetched_at)
    sha = cat.put_raw("ops_messages", body, url, fetched_at, ".html")
    by_month: dict[str, list[dict[str, object]]] = defaultdict(list)
    for r in msgs:
        by_month[str(r["published_at"])[:7]].append(r)
    for month, rows in by_month.items():
        write_items(rows, "ops_messages", f"{sha}|{month}", cat.root / "items")
    write_items(statuses, "ops_status", f"{sha}|{fetched_at.isoformat()}", cat.root / "items")
    return len(msgs)


def import_stage0(cat: Catalog, stage0: Path, ops_base: str) -> int:
    """Import Operations Messages captured in Stage 0 (ERCOT pages and Wayback copies)."""
    n = 0
    for p in sorted(stage0.glob("ops/*/*.html")):
        at = dt.datetime.strptime(p.parent.name, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        n += store_ops(cat, p.read_bytes(), f"{ops_base}?m={p.stem[4:]}&y={p.stem[:4]}", at)
    for p in sorted(stage0.glob("ops_wayback/*.html")):
        at = dt.datetime.strptime(p.stem, "%Y%m%d%H%M%S").replace(tzinfo=UTC)
        try:
            n += store_ops(cat, p.read_bytes(), f"https://web.archive.org/web/{p.stem}id_/{ops_base}", at)
        except ParseError as e:
            log.error("wayback_unparsed", file=p.name, reason=str(e))
    return n
