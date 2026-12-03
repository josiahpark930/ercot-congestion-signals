"""Turn raw documents into vintaged rows. Append-only: a part file is written once, atomically."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

import duckdb
import openpyxl

from . import log
from .catalog import Catalog, Doc
from .config import Source
from .db import connect
from .timeutil import CPT, UTC, NonexistentTime, hour_map, local_to_utc

PARSER_VERSION = "2"
ITEM_PARSERS = {"outages_xlsx"}


class ParseError(RuntimeError):
    """Input did not match what the parser requires; nothing is written."""


# Each SQL selects from `src` (all-varchar rows with doc_id) and yields
# series, location, d (date), he, flag, qtr (0-3 or NULL for hourly), value, doc_id.
_HE = "CAST(split_part(trim({}), ':', 1) AS INTEGER)"
_D = "CAST(strptime(trim({}), '%m/%d/%Y') AS DATE)"
_PREFIX = "'^(GEN|COP_HSL|STWPF|WGRPP|STPPF|PVGRPP)_(.*)$'"


def _wide(where: str, exclude: str) -> str:
    return f"""
      SELECT 'load_forecast' AS series, col AS location, {_D.format("DeliveryDate")} AS d,
        {_HE.format("HourEnding")} AS he, trim(DSTFlag) AS flag, NULL::INTEGER AS qtr,
        CAST(val AS DOUBLE) AS value, doc_id
      FROM (UNPIVOT (SELECT * FROM src WHERE {where})
        ON COLUMNS(* EXCLUDE (DeliveryDate, HourEnding, DSTFlag, doc_id{exclude}))
        INTO NAME col VALUE val)"""


_SETTLE = "CASE WHEN trim(SettlementPointType) IN ('LZEW', 'LZ_DCEW') THEN 'spp_ew' ELSE 'spp' END"

HOURLY_SQL: dict[str, str] = {
    "load_model": _wide("trim(InUseFlag) = 'Y'", ", Model, InUseFlag"),
    "load_wide": _wide("TRUE", ""),
    "renewables": f"""
      SELECT CASE WHEN col = 'SYSTEM_WIDE_HSL' THEN 'HSL'
          ELSE regexp_extract(col, {_PREFIX}, 1) END AS series,
        CASE WHEN col = 'SYSTEM_WIDE_HSL' THEN 'SYSTEM_WIDE' ELSE regexp_extract(col, {_PREFIX}, 2) END
          AS location,
        {_D.format("DELIVERY_DATE")} AS d, {_HE.format("HOUR_ENDING")} AS he, trim(DSTFlag) AS flag,
        NULL::INTEGER AS qtr, CAST(val AS DOUBLE) AS value, doc_id
      FROM (UNPIVOT src ON COLUMNS(* EXCLUDE (DELIVERY_DATE, HOUR_ENDING, DSTFlag, doc_id))
        INTO NAME col VALUE val)""",
    "dam_spp": f"""
      SELECT 'spp' AS series, trim(SettlementPoint) AS location, {_D.format("DeliveryDate")} AS d,
        {_HE.format("HourEnding")} AS he, trim(DSTFlag) AS flag, NULL::INTEGER AS qtr,
        CAST(SettlementPointPrice AS DOUBLE) AS value, doc_id FROM src""",
    "rt_spp": f"""
      SELECT {_SETTLE} AS series, trim(SettlementPointName) AS location, {_D.format("DeliveryDate")} AS d,
        CAST(DeliveryHour AS INTEGER) AS he, trim(DSTFlag) AS flag,
        CAST(DeliveryInterval AS INTEGER) - 1 AS qtr, CAST(SettlementPointPrice AS DOUBLE) AS value, doc_id
      FROM src""",
    "dam_spp_corr": f"""
      SELECT 'spp' AS series, trim(SettlementPoint) AS location, {_D.format("DeliveryDate")} AS d,
        {_HE.format("DeliveryHour")} AS he, trim(DSTFlag) AS flag, NULL::INTEGER AS qtr,
        CAST(SPPCorrected AS DOUBLE) AS value, doc_id FROM src""",
    "rt_spp_corr": f"""
      SELECT {_SETTLE} AS series, trim(SettlementPointName) AS location, {_D.format("DeliveryDate")} AS d,
        CAST(DeliveryHour AS INTEGER) AS he, trim(DSTFlag) AS flag,
        CAST(DeliveryInterval AS INTEGER) - 1 AS qtr, CAST(SPPCorrected AS DOUBLE) AS value, doc_id
      FROM src""",
    "dam_shadow": f"""
      SELECT series, location, d, he, flag, NULL::INTEGER AS qtr, value, doc_id FROM (
        UNPIVOT (SELECT concat_ws('|', trim(ConstraintName), trim(ContingencyName),
            coalesce(trim(FromStation), ''), coalesce(trim(ToStation), '')) AS location,
          {_D.format("DeliveryDate")} AS d, {_HE.format("HourEnding")} AS he, trim(DSTFlag) AS flag, doc_id,
          CAST(ShadowPrice AS DOUBLE) AS shadow_price, CAST(ConstraintLimit AS DOUBLE) AS limit_mw,
          CAST(ConstraintValue AS DOUBLE) AS flow_mw, CAST(ViolationAmount AS DOUBLE) AS violated_mw,
          CAST(FromStationkV AS DOUBLE) AS from_kv FROM src)
        ON shadow_price, limit_mw, flow_mw, violated_mw, from_kv INTO NAME series VALUE value)""",
    # RUC studies (NP5-753 weekly, NP5-755 hourly): constraints ERCOT expects to be active or binding.
    "ruc": f"""
      SELECT series, location, d, he, flag, NULL::INTEGER AS qtr, max(value) AS value, doc_id FROM (
        UNPIVOT (SELECT concat_ws('|', trim(ConstraintName), trim(ContingencyName),
            coalesce(trim(FromStation), ''), coalesce(trim(ToStation), '')) AS location,
          {_D.format("DeliveryDate")} AS d, {_HE.format("HourEnding")} AS he, trim(DSTFlag) AS flag, doc_id,
          CAST("Limit" AS DOUBLE) AS limit_mw, CAST("Value" AS DOUBLE) AS flow_mw,
          CAST(ViolationAmount AS DOUBLE) AS violated_mw FROM src)
        ON limit_mw, flow_mw, violated_mw INTO NAME series VALUE value)
      GROUP BY series, location, d, he, flag, doc_id""",
}

# Run-stamped rather than hourly; valid_start is the SCED run, valid_end five minutes later.
SCED_SQL = """
  SELECT series, location, ts, flag, value, doc_id FROM (
    UNPIVOT (SELECT concat_ws('|', trim(ConstraintName), trim(ContingencyName),
        coalesce(trim(FromStation), ''), coalesce(trim(ToStation), '')) AS location,
      strptime(trim(SCEDTimeStamp), '%m/%d/%Y %H:%M:%S') AS ts, trim(RepeatedHourFlag) AS flag, doc_id,
      CAST(ShadowPrice AS DOUBLE) AS shadow_price, CAST(MaxShadowPrice AS DOUBLE) AS max_shadow_price,
      CAST("Limit" AS DOUBLE) AS limit_mw, CAST("Value" AS DOUBLE) AS flow_mw,
      CAST(ViolatedMW AS DOUBLE) AS violated_mw, CAST(FromStationkV AS DOUBLE) AS from_kv FROM src)
    ON shadow_price, max_shadow_price, limit_mw, flow_mw, violated_mw, from_kv
    INTO NAME series VALUE value)"""


def doc_payload(cat: Catalog, doc: Doc, cache: dict[str, zipfile.ZipFile]) -> tuple[str, bytes]:
    """Return (filename, bytes) of the single file inside a document's own zip."""
    if doc.sha is None or doc.member is None:
        raise ParseError(f"doc {doc.doc_id} has no bytes")
    if doc.sha not in cache:
        cache.clear()
        cache[doc.sha] = zipfile.ZipFile(io.BytesIO(cat.read_raw(doc.sha)))
    inner = zipfile.ZipFile(io.BytesIO(cache[doc.sha].read(doc.member)))
    names = inner.namelist()
    if len(names) != 1:
        raise ParseError(f"doc {doc.doc_id}: expected one file, got {names}")
    return names[0], inner.read(names[0])


def part_name(docs: list[Doc]) -> str:
    """Deterministic part name, so re-running after a crash rewrites the same file."""
    key = PARSER_VERSION + "," + ",".join(str(d.doc_id) for d in docs)
    return "part-" + hashlib.sha256(key.encode()).hexdigest()[:20] + ".parquet"


def _write_csv(path: Path, rows: list[tuple[Any, ...]]) -> None:
    with path.open("w", newline="") as f:
        csv.writer(f).writerows(rows)


def normalise_values(cat: Catalog, name: str, src: Source, docs: list[Doc], out_dir: Path) -> tuple[str, int]:
    """Parse documents into one parquet part. Returns (part path, rows)."""
    source = src.target or name
    part = out_dir / f"source={source}" / f"month={(docs[0].published_at or '')[:7]}" / part_name(docs)
    part.parent.mkdir(parents=True, exist_ok=True)
    cache: dict[str, zipfile.ZipFile] = {}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # Headers can differ between documents, so each header gets its own read.
        by_header: dict[bytes, list[Path]] = defaultdict(list)
        meta: list[tuple[Any, ...]] = []
        for d in docs:
            _, body = doc_payload(cat, d, cache)
            head = body.split(b"\n", 1)[0].strip()
            p = tmp / f"{d.doc_id}.csv"
            p.write_bytes(body)
            by_header[head].append(p)
            meta.append((d.doc_id, d.published_at, d.posted_at, d.fetched_at))
        _write_csv(tmp / "meta.txt", meta)
        con = connect()
        con.execute(
            f"CREATE TABLE meta AS SELECT * FROM read_csv('{tmp}/meta.txt', header=false, columns="
            "{'doc_id':'BIGINT','published_at':'TIMESTAMPTZ','posted_at':'TIMESTAMPTZ','fetched_at':'TIMESTAMPTZ'})"
        )
        con.execute(
            "CREATE TABLE rows_out(series VARCHAR, location VARCHAR, valid_start TIMESTAMPTZ,"
            " valid_end TIMESTAMPTZ, value DOUBLE, doc_id BIGINT)"
        )
        for files in by_header.values():
            listing = "[" + ",".join(f"'{p}'" for p in files) + "]"
            con.execute(
                "CREATE OR REPLACE TABLE src AS SELECT * EXCLUDE (filename),"
                " CAST(regexp_extract(filename, '([0-9]+)\\.csv$', 1) AS BIGINT) AS doc_id"
                f" FROM read_csv({listing}, header=true, all_varchar=true, filename=true)"
            )
            if src.parser == "sced_shadow":
                _sced(con, tmp)
            else:
                _hourly(con, src.parser, tmp)
        bad = con.execute("SELECT count(*) FROM rows_out WHERE valid_start IS NULL").fetchone()
        if bad and bad[0]:
            sample = con.execute("SELECT * FROM rows_out WHERE valid_start IS NULL LIMIT 3").fetchall()
            raise ParseError(f"{name}: {bad[0]} rows with unmappable times, e.g. {sample}")
        tmp_part = part.with_suffix(".tmp")
        con.execute(
            f"""COPY (SELECT DISTINCT series, location, valid_start, valid_end, value, published_at,
                  posted_at, doc_id AS version, fetched_at
                FROM rows_out JOIN meta USING (doc_id) ORDER BY series, location, valid_start, published_at)
                TO '{tmp_part}' (FORMAT parquet, COMPRESSION zstd)"""
        )
        n = con.execute(f"SELECT count(*) FROM read_parquet('{tmp_part}')").fetchone()
        con.close()
    os.replace(tmp_part, part)
    return str(part), int(n[0]) if n else 0


def _hourly(con: duckdb.DuckDBPyConnection, parser: str, tmp: Path) -> None:
    con.execute(f"CREATE OR REPLACE TABLE parsed AS {HOURLY_SQL[parser]}")
    days = [r[0] for r in con.execute("SELECT DISTINCT d FROM parsed").fetchall()]
    if parser == "renewables":
        _relabel_spring_hour(con, days)
    _write_csv(
        tmp / "hours.txt",
        [(d.isoformat(), he, flag, s.isoformat()) for d in days for he, flag, s in hour_map(d)],
    )
    con.execute(
        f"""CREATE OR REPLACE TABLE hours AS SELECT * FROM read_csv('{tmp}/hours.txt', header=false,
          columns={{'d':'DATE','he':'INTEGER','flag':'VARCHAR','h0':'TIMESTAMPTZ'}})"""
    )
    con.execute(
        """INSERT INTO rows_out
        SELECT series, location, h0 + INTERVAL 15 MINUTE * coalesce(qtr, 0),
          h0 + INTERVAL 15 MINUTE * coalesce(qtr + 1, 4), value, doc_id
        FROM parsed LEFT JOIN hours USING (d, he, flag)"""
    )


def _relabel_spring_hour(con: duckdb.DuckDBPyConnection, days: list[dt.date]) -> None:
    """Regional solar files label 01:00-02:00 on the spring DST day HE3 and never HE2 (2026-03-08).

    Relabelled only where the file has no HE2, so a genuinely impossible hour still fails.
    """
    for d in days:
        if 3 not in {he for he, _, _ in hour_map(d)}:
            r = con.execute(
                """UPDATE parsed SET he = 2 WHERE d = ? AND he = 3 AND doc_id NOT IN
                (SELECT doc_id FROM parsed WHERE d = ? AND he = 2)""",
                [d, d],
            ).fetchone()
            if r and r[0]:
                log.info("spring_hour_relabelled", day=d, rows=r[0])


def _sced(con: duckdb.DuckDBPyConnection, tmp: Path) -> None:
    con.execute(f"CREATE OR REPLACE TABLE parsed AS {SCED_SQL}")
    stamps = []
    for ts, flag in con.execute("SELECT DISTINCT ts, flag FROM parsed").fetchall():
        stamps.append((ts.isoformat(), flag, local_to_utc(ts, repeated=flag == "Y").isoformat()))
    _write_csv(tmp / "stamps.txt", stamps)
    con.execute(
        f"""CREATE OR REPLACE TABLE stamps AS SELECT * FROM read_csv('{tmp}/stamps.txt', header=false,
          columns={{'ts':'TIMESTAMP','flag':'VARCHAR','u':'TIMESTAMPTZ'}})"""
    )
    con.execute(
        """INSERT INTO rows_out SELECT series, location, u, u + INTERVAL 5 MINUTE, value, doc_id
        FROM parsed LEFT JOIN stamps USING (ts, flag)"""
    )


# ---- items: text-like records -------------------------------------------------------------


def write_items(rows: list[dict[str, Any]], source: str, key: str, out_dir: Path) -> str:
    """Write item rows to a deterministic parquet part; empty input writes nothing."""
    if not rows:
        return "empty"
    month = min(str(r["published_at"]) for r in rows)[:7]
    part = (
        out_dir
        / f"source={source}"
        / f"month={month}"
        / f"part-{hashlib.sha256(key.encode()).hexdigest()[:20]}.parquet"
    )
    part.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        j = Path(td) / "rows.json"
        j.write_text("\n".join(json.dumps(r, default=str) for r in rows))
        con = connect()
        tmp_part = part.with_suffix(".tmp")
        con.execute(
            f"""COPY (SELECT * FROM read_json('{j}', format='newline_delimited', columns={{
              'item_id':'VARCHAR','valid_start':'TIMESTAMPTZ','valid_end':'TIMESTAMPTZ',
              'published_at':'TIMESTAMPTZ','version':'BIGINT','fetched_at':'TIMESTAMPTZ',
              'text':'VARCHAR','attrs':'VARCHAR'}}) ORDER BY published_at)
            TO '{tmp_part}' (FORMAT parquet, COMPRESSION zstd)"""
        )
        con.close()
    os.replace(tmp_part, part)
    return str(part)


def _local(v: Any) -> str | None:
    """Outage timestamps carry no DST flag; the first occurrence is used in the repeated hour."""
    if not isinstance(v, dt.datetime):
        return None
    try:
        return local_to_utc(v).isoformat()
    except NonexistentTime:
        return local_to_utc(v + dt.timedelta(hours=1)).isoformat()


def parse_outages(body: bytes, doc: Doc) -> list[dict[str, Any]]:
    """Rows of one Unplanned Resource Outages workbook, keyed by posting time."""
    wb = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    table = list(wb["Unplanned Resource Outages"].iter_rows(values_only=True))
    head_at = next((i for i, r in enumerate(table) if r and r[0] == "Resource Name"), None)
    if head_at is None:
        raise ParseError(f"doc {doc.doc_id}: header row not found")
    asof = next((str(r[0]) for r in table[:head_at] if r[0] and "Current as of" in str(r[0])), "")
    head = [str(h) for h in table[head_at]]
    need = {"Resource Unit Code", "Outage Type", "Actual Outage Start", "Nature Of Work"}
    if not need <= set(head):
        raise ParseError(f"doc {doc.doc_id}: unexpected columns {head}")
    out = []
    seen: dict[str, int] = defaultdict(int)
    for row in table[head_at + 1 :]:
        r = dict(zip(head, row, strict=False))
        if not isinstance(r.get("Resource Unit Code"), str):
            continue  # trailing run-time footer
        base = f"{r['Resource Unit Code']}|{r['Outage Type']}|{r['Actual Outage Start']}"
        seen[base] += 1
        attrs = {k: (v.isoformat() if isinstance(v, dt.datetime) else v) for k, v in r.items()}
        attrs["snapshot"] = asof
        out.append(
            {
                "item_id": f"{base}#{seen[base]}",
                "valid_start": _local(r["Actual Outage Start"]),
                "valid_end": _local(r.get("Actual End Date") or r.get("Planned End Date")),
                "published_at": doc.published_at,
                "version": doc.doc_id,
                "fetched_at": doc.fetched_at,
                "text": f"{r['Outage Type']} outage: {r['Resource Name']} {r['Resource Unit Code']}"
                f" ({r.get('Fuel Type')}): {r['Nature Of Work']}",
                "attrs": json.dumps(attrs, default=str),
            }
        )
    return out


def normalise_items(cat: Catalog, name: str, docs: list[Doc], out_dir: Path) -> tuple[str, int]:
    """Parse item documents (outage workbooks)."""
    cache: dict[str, zipfile.ZipFile] = {}
    rows: list[dict[str, Any]] = []
    for d in docs:
        rows += parse_outages(doc_payload(cat, d, cache)[1], d)
    return write_items(rows, name, part_name(docs), out_dir), len(rows)


# ---- operations messages ------------------------------------------------------------------

_ROW = re.compile(
    r'<td class="datetime">(.*?)</td>\s*<td class="summary">(.*?)</td>\s*'
    r'<td class="type">(.*?)</td>\s*<td class="priority">(.*?)</td>',
    re.S,
)


def parse_ops(body: bytes, fetched_at: dt.datetime) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split an Operations Messages page into (messages, statuses).

    A message is public at its own timestamp. Its Active/Cancelled status may be edited later, so
    statuses are separate rows published only when we saw them. In the repeated fall hour the
    later instant is used, so nothing is treated as known too early.
    """
    import gzip
    import html

    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    text = body.decode("utf8", "replace")
    if "Operations Messages" not in text:
        raise ParseError("not an Operations Messages page")
    msgs, statuses = [], []
    seen: dict[str, int] = defaultdict(int)
    for raw in _ROW.findall(text):
        when, summary, kind, status = (
            re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip() for c in raw
        )
        naive = dt.datetime.strptime(when, "%b %d, %Y %I:%M:%S %p")
        ambiguous = (
            naive.replace(tzinfo=CPT, fold=0).utcoffset() != naive.replace(tzinfo=CPT, fold=1).utcoffset()
        )
        published = local_to_utc(naive, repeated=ambiguous)
        base = hashlib.sha256(f"{when}|{summary}|{kind}".encode()).hexdigest()[:16]
        seen[base] += 1
        item = f"{base}#{seen[base]}"
        common = {"item_id": item, "valid_start": published, "valid_end": None, "fetched_at": fetched_at}
        msgs.append(
            common
            | {"published_at": published, "version": 1, "text": summary, "attrs": json.dumps({"type": kind})}
        )
        statuses.append(
            common
            | {
                "published_at": fetched_at,
                "version": int(fetched_at.timestamp()),
                "text": status,
                "attrs": "{}",
            }
        )
    if not msgs and "No messages" not in text:
        log.info("ops_page_empty", fetched_at=fetched_at.astimezone(UTC))
    return msgs, statuses
