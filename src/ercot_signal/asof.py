"""The only read path for features: nothing published at or after the decision time is visible."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import duckdb

from .config import Span
from .db import connect


class LeakageError(AssertionError):
    """A row published at or after the decision time reached a consumer."""


def _aware(t: dt.datetime) -> dt.datetime:
    if t.tzinfo is None:
        raise ValueError("naive datetime; pass tz-aware")
    return t


class AsOf:
    """View of the vintage store as it was publicly known strictly before `decision_time`."""

    def __init__(
        self,
        data_dir: Path,
        decision_time: dt.datetime,
        text_gaps: Sequence[Span] = (),
        blackout: Span | None = None,
    ) -> None:
        """`blackout` hides everything published inside it (the final test's development check uses it
        to keep the lockbox's publications out of features for later days)."""
        self.t = _aware(decision_time)
        self._dir = data_dir
        self._gaps = text_gaps
        self._blackout = blackout
        self._con = connect()

    def _published(self) -> tuple[str, list[Any]]:
        """WHERE clause and parameters: published before t and outside the blackout."""
        if self._blackout is None:
            return "published_at < ?", [self.t]
        b = self._blackout
        return "published_at < ? AND NOT (published_at >= ? AND published_at < ?)", [self.t, b.start, b.end]

    def _scan(self, kind: str, source: str) -> str | None:
        base = self._dir / kind / f"source={source}"
        cutoff = f"{self.t.astimezone(dt.UTC):%Y-%m}"
        # Months are keyed by the first document in a part, so later months cannot hold earlier rows.
        files = [p for p in base.glob("month=*/*.parquet") if p.parent.name[6:] <= cutoff]
        if not files:
            return None
        return "read_parquet([" + ",".join(f"'{p}'" for p in sorted(files)) + "], hive_partitioning=false)"

    def values(
        self,
        source: str,
        *,
        series: str | None = None,
        locations: Sequence[str] = (),
        valid_from: dt.datetime | None = None,
        valid_to: dt.datetime | None = None,
        all_vintages: bool = False,
    ) -> list[dict[str, Any]]:
        """Rows with valid_start in [valid_from, valid_to), newest vintage per key unless all_vintages."""
        scan = self._scan("vintage", source)
        if scan is None:
            return []
        pub, args = self._published()
        where = [pub]
        params: list[Any] = list(args)
        if series is not None:
            where.append("series = ?")
            params.append(series)
        if locations:
            where.append(f"location IN ({','.join('?' * len(locations))})")
            params += list(locations)
        if valid_from is not None:
            where.append("valid_start >= ?")
            params.append(_aware(valid_from))
        if valid_to is not None:
            where.append("valid_start < ?")
            params.append(_aware(valid_to))
        qualify = (
            "QUALIFY row_number() OVER (PARTITION BY series, location, valid_start,"
            " published_at, version) = 1"
            if all_vintages
            else "QUALIFY row_number() OVER (PARTITION BY series, location, valid_start"
            " ORDER BY published_at DESC, version DESC) = 1"
        )
        rows = self._fetch(
            f"SELECT '{source}' AS source, * FROM {scan} WHERE {' AND '.join(where)} {qualify}"
            " ORDER BY series, location, valid_start, published_at, version",
            params,
        )
        check_no_leakage(rows, self.t)
        return rows

    def items(
        self, source: str, *, published_from: dt.datetime | None = None, all_vintages: bool = False
    ) -> list[dict[str, Any]]:
        """Text-like records known before the decision time."""
        scan = self._scan("items", source)
        if scan is None:
            return []
        pub, params = self._published()
        extra = ""
        if published_from is not None:
            extra = " AND published_at >= ?"
            params.append(_aware(published_from))
        key = "item_id, published_at, version" if all_vintages else "item_id"
        rows = self._fetch(
            f"SELECT '{source}' AS source, * FROM {scan} WHERE {pub}{extra}"
            f" QUALIFY row_number() OVER (PARTITION BY {key} ORDER BY published_at DESC, version DESC) = 1"
            " ORDER BY published_at, item_id",
            params,
        )
        check_no_leakage(rows, self.t)
        return rows

    def latest_published(self, source: str, series: str | None = None) -> dt.datetime | None:
        """Newest publication visible for a source."""
        scan = self._scan("vintage", source)
        if scan is None:
            return None
        pub, params = self._published()
        sql = f"SELECT max(published_at) AS m FROM {scan} WHERE {pub}"
        if series:
            sql += " AND series = ?"
            params.append(series)
        out = self._fetch(sql, params)[0]["m"]
        return out if isinstance(out, dt.datetime) else None

    def duplicate_keys(self, source: str, since: dt.datetime) -> int:
        """Count rows sharing a full key (source, location, valid_for, published_at, version)."""
        scan = self._scan("vintage", source)
        if scan is None:
            return 0
        r = self._fetch(
            f"""SELECT count(*) AS n FROM (SELECT 1 FROM {scan} WHERE published_at < ? AND published_at >= ?
            GROUP BY series, location, valid_start, published_at, version HAVING count(*) > 1)""",
            [self.t, _aware(since)],
        )
        return int(r[0]["n"])

    def text_covered(self, start: dt.datetime, end: dt.datetime) -> bool:
        """False if any of [start, end) falls in a known unrecoverable text gap."""
        return not any(g.start < end and start < g.end for g in self._gaps)

    def _fetch(self, sql: str, params: list[Any]) -> list[dict[str, Any]]:
        cur: duckdb.DuckDBPyConnection = self._con.execute(sql, params)
        cols = [c[0] for c in cur.description or []]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def check_no_leakage(rows: Sequence[dict[str, Any]], decision_time: dt.datetime) -> None:
    """Raise if any row lacks a publish time or was published at or after the decision time."""
    for r in rows:
        p = r.get("published_at")
        if not isinstance(p, dt.datetime) or p.tzinfo is None or p >= decision_time:
            raise LeakageError(f"published_at={p} is not before {decision_time}: {r}")
