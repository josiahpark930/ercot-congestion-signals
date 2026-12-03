"""ERCOT Market Notices: list through the archive search form, fetch each notice page once.

Each notice ID (revisions get their own ID: -01, -02, ...) becomes one item. `published_at` is the
"Sent:" time printed on the notice (CPT). Pages are stored raw before parsing and never refetched,
so an edit ERCOT makes after we capture a notice is not seen; for notices captured after the fact,
earlier edits are not detectable either.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import time
from collections import defaultdict
from collections.abc import Callable
from typing import Any

import httpx

from . import log
from .catalog import Catalog
from .normalise import ParseError, write_items
from .timeutil import CPT, UTC

BASE = "https://www.ercot.com/services/comm/mkt_notices"
CATEGORIES = [
    "Contracts / RFP",
    "Credit / Financial",
    "CRR",
    "Education / Training",
    "Extracts / Reports",
    "General",
    "Legal",
    "Market Rules / System Changes",
    "Operations",
    "Outages",
    "Releases",
    "Retail Operations",
    "Settlements",
]
ROW = re.compile(
    r'<td>(\d{2}/\d{2}/\d{4})</td>\s*<td><a href="/services/comm/mkt_notices/([A-Z]-[A-Z]\d{6}-\d{2})"'
    r'\s+title="([^"]*)"'
)
FIELDS = [
    "NOTICE DATE",
    "NOTICE TYPE",
    "SHORT DESCRIPTION",
    "INTENDED AUDIENCE",
    "DAYS AFFECTED",
    "LONG DESCRIPTION",
]


def _get(
    http: httpx.Client, url: str, sleep: Callable[[float], None], tries: int = 6, **kw: Any
) -> httpx.Response:
    """GET with exponential backoff on connection errors, 429 and 5xx."""
    for attempt in range(tries):
        try:
            r = http.get(url, **kw)
            if r.status_code != 429 and r.status_code < 500:
                return r
            reason = f"status {r.status_code}"
        except httpx.TransportError as e:
            reason = type(e).__name__
        wait = min(5 * 2**attempt, 120)
        log.error("notice_http_retry", url=url, reason=reason, attempt=attempt + 1, wait_s=wait)
        sleep(wait)
    raise RuntimeError(f"giving up on {url} after {tries} tries")


def parse_list(body: str) -> list[dict[str, str]]:
    """Rows of one archive results page: list date, notice id, title."""
    return [{"list_date": d, "notice_id": i, "title": html.unescape(t)} for d, i, t in ROW.findall(body)]


def _text(body: str) -> str:
    m = re.search(r'<div[^>]*id="mainContainer"[^>]*>(.*)', body, re.S)
    s = m.group(1) if m else body
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>|</p>|</div>|</li>|</tr>", "\n", s, flags=re.I)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    s = re.sub(r"[ \t\xa0]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()


def parse_notice(body: str, notice_id: str) -> dict[str, Any]:
    """Fields of one notice page; raises ParseError without a usable Sent time."""
    text = _text(body)
    m = re.search(r"Sent:\s*(\d{1,2}/\d{1,2}/\d{2,4}),?\s+(\d{1,2}:\d{2})\s*([AP]M)", text)
    if not m:
        raise ParseError(f"{notice_id}: no Sent time")
    d, hm, ap = m.groups()
    fmt = "%m/%d/%y" if len(d.split("/")[-1]) == 2 else "%m/%d/%Y"
    sent = dt.datetime.strptime(f"{d} {hm} {ap}", f"{fmt} %I:%M %p").replace(tzinfo=CPT).astimezone(UTC)
    fields: dict[str, str] = {}
    labels = "|".join(re.escape(f) for f in FIELDS)
    for f in FIELDS:
        fm = re.search(rf"{re.escape(f)}:\s*(.*?)(?=\n\s*(?:{labels}|[A-Z][A-Z /]{{3,}}):|\Z)", text, re.S)
        if fm:
            fields[f] = fm.group(1).strip()
    return {"sent": sent, "fields": fields, "text": text}


def list_all(
    http: httpx.Client,
    start: dt.date,
    end: dt.date,
    pause: float,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, str]]:
    """Every notice in [start, end], with its archive category (one listing per category)."""
    out: dict[str, dict[str, str]] = {}
    # Category listings first (to label each notice); then all categories, since some notices have none.
    for cat in [*CATEGORIES, ""]:
        page = 1
        while True:
            r = _get(
                http,
                f"{BASE}/archives",
                sleep,
                params={
                    "page": page,
                    "category": cat,
                    "sd": str(start),
                    "ed": str(end),
                    "pageSize": 100,
                    "order": "down",
                },
            )
            r.raise_for_status()
            rows = parse_list(r.text)
            for row in rows:
                out.setdefault(row["notice_id"], {**row, "category": cat or "none"})
            sleep(pause)
            if len(rows) < 100:
                break
            page += 1
    return sorted(out.values(), key=lambda x: x["notice_id"])


def capture(
    cat: Catalog,
    start: dt.date,
    end: dt.date,
    now: dt.datetime,
    pause: float = 2.1,
    http: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, int]:
    """List notices in the window and fetch every one not yet stored. Resumable."""
    http = http or httpx.Client(timeout=60, headers={"User-Agent": "python-httpx"}, follow_redirects=True)
    listed = list_all(http, start, end, pause, sleep)
    seen = _seen(cat)
    rows_by_month: dict[str, list[dict[str, Any]]] = defaultdict(list)
    fetched = failed = 0
    for row in listed:
        nid = row["notice_id"]
        if nid in seen:
            continue
        url = f"{BASE}/{nid}"
        r = _get(http, url, sleep)
        sleep(pause)
        if r.status_code != 200:
            failed += 1
            log.error("notice_fetch_failed", notice=nid, status=r.status_code)
            continue
        cat.put_raw("market_notices", r.content, url, now, ".html")
        try:
            p = parse_notice(r.text, nid)
        except ParseError as e:
            failed += 1
            log.error("notice_unparsed", notice=nid, reason=str(e))
            continue
        f = p["fields"]
        rows_by_month[str(p["sent"])[:7]].append(
            {
                "item_id": nid,
                "valid_start": p["sent"],
                "valid_end": None,
                "published_at": p["sent"],
                "version": 1,
                "fetched_at": now,
                "text": f"{row['title']}\n{f.get('LONG DESCRIPTION', '')}".strip(),
                "attrs": json.dumps(
                    {
                        "category": row["category"],
                        "prefix": nid[0],
                        "notice_type": f.get("NOTICE TYPE"),
                        "days_affected": f.get("DAYS AFFECTED"),
                        "audience": f.get("INTENDED AUDIENCE"),
                        "list_date": row["list_date"],
                    }
                ),
            }
        )
        fetched += 1
        if fetched % 25 == 0:  # flush often so an interrupted backfill resumes where it stopped
            _flush(cat, rows_by_month, f"{now.isoformat()}|{fetched}")
    _flush(cat, rows_by_month, f"{now.isoformat()}|end")
    return {
        "listed": len(listed),
        "fetched": fetched,
        "failed": failed,
        "already_had": len(listed) - fetched - failed,
    }


def _flush(cat: Catalog, rows_by_month: dict[str, list[dict[str, Any]]], key: str) -> None:
    for month, rows in rows_by_month.items():
        write_items(rows, "market_notices", f"{key}|{month}", cat.root / "items")
    rows_by_month.clear()


def _seen(cat: Catalog) -> set[str]:
    base = cat.root / "items" / "source=market_notices"
    files = sorted(base.glob("month=*/*.parquet"))
    if not files:
        return set()
    from .db import connect

    lst = ",".join(f"'{p}'" for p in files)
    return {r[0] for r in connect().execute(f"SELECT DISTINCT item_id FROM read_parquet([{lst}])").fetchall()}
