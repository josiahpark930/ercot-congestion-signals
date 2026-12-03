"""Hourly settlement prices, path spreads, DART and scarcity labels.

Targets are outcomes, so they use the final (latest) vintage of every price. Every row also
carries the value as first published and `known_at`, the first instant the whole hour was
public. Benchmarks and later features may only use the `*_first` values of rows with
`known_at` strictly before their decision time; corrections are ignored by them, which can
only make them less informed, never leak.

A PTP obligation settles on the mean of the four 15-minute RT prices, so an hour's RT price
is that mean and needs all four intervals.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from collections.abc import Sequence
from pathlib import Path

import duckdb

from . import log
from .config import PathSpec
from .db import connect

HOURLY_FILE = "derived/hourly_prices.parquet"


def _scan(data_dir: Path, source: str) -> str:
    files = sorted((data_dir / "vintage" / f"source={source}").glob("month=*/*.parquet"))
    if not files:
        raise FileNotFoundError(f"no vintage files for {source}")
    return "read_parquet([" + ",".join(f"'{p}'" for p in files) + "], hive_partitioning=false)"


def _local_columns(ts: str) -> str:
    """delivery_date, he and dst_flag (ERCOT labels) of a UTC hour start."""
    local = f"({ts} AT TIME ZONE 'America/Chicago')"
    prev = f"(({ts} - INTERVAL 1 HOUR) AT TIME ZONE 'America/Chicago')"
    return (
        f"CAST({local} AS DATE) AS delivery_date, hour({local}) + 1 AS he,"
        f" CASE WHEN date_trunc('hour', {local}) = date_trunc('hour', {prev}) THEN 'Y' ELSE 'N' END"
        " AS dst_flag"
    )


def build_hourly(data_dir: Path, start: dt.date, end: dt.date) -> Path:
    """Rebuild the hourly price table for delivery days in [start, end]; returns its path.

    Derived and fully reproducible from the vintage store, so it is replaced whole.
    """
    con = connect()
    lo = f"(DATE '{start}'::TIMESTAMP AT TIME ZONE 'America/Chicago')"
    hi = f"(DATE '{end + dt.timedelta(days=1)}'::TIMESTAMP AT TIME ZONE 'America/Chicago')"
    out = data_dir / HOURLY_FILE
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp.parquet")
    con.execute(f"""
      COPY (
        WITH rt_iv AS (
          SELECT location, valid_start,
            arg_min(value, (published_at, version)) AS first_v,
            arg_max(value, (published_at, version)) AS final_v,
            min(published_at) AS first_pub
          FROM {_scan(data_dir, "rt_spp")}
          WHERE series = 'spp' AND valid_start >= {lo} AND valid_start < {hi}
          GROUP BY ALL),
        rt AS (
          SELECT location, date_trunc('hour', valid_start) AS hour_start,
            avg(first_v) AS rt_first, avg(final_v) AS rt_final, max(first_pub) AS rt_known_at,
            count(*) AS rt_intervals
          FROM rt_iv GROUP BY ALL),
        da AS (
          SELECT location, valid_start AS hour_start,
            arg_min(value, (published_at, version)) AS da_first,
            arg_max(value, (published_at, version)) AS da_final,
            min(published_at) AS da_known_at
          FROM {_scan(data_dir, "dam_spp")}
          WHERE series = 'spp' AND valid_start >= {lo} AND valid_start < {hi}
          GROUP BY ALL)
        SELECT location, hour_start, {_local_columns("hour_start")},
          da_first, da_final, da_known_at, rt_first, rt_final, rt_known_at,
          coalesce(rt_intervals, 0) AS rt_intervals
        FROM da FULL OUTER JOIN rt USING (location, hour_start)
        ORDER BY location, hour_start
      ) TO '{tmp}' (FORMAT parquet)""")
    os.replace(tmp, out)
    n = con.execute(f"SELECT count(*), count(DISTINCT location) FROM '{out}'").fetchall()[0]
    meta = {
        "start": str(start),
        "end": str(end),
        "rows": n[0],
        "locations": n[1],
        "built_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    out.with_suffix(".json").write_text(json.dumps(meta, indent=1))
    log.info("hourly_built", **meta)
    return out


def hourly_view(
    con: duckdb.DuckDBPyConnection, data_dir: Path, exclude: tuple[dt.date, dt.date] | None = None
) -> None:
    """Register `hourly` over the derived table, optionally without the delivery days in `exclude`.

    Everything downstream (targets, paths, scarcity labels and their percentile history, benchmarks,
    price-lag features) reads prices through this view, so an excluded span is invisible to all of it.
    """
    path = data_dir / HOURLY_FILE
    if not path.exists():
        raise FileNotFoundError(f"{path} missing: run `ercot-signal build-targets`")
    where = ""
    if exclude is not None:
        where = f" WHERE delivery_date NOT BETWEEN DATE '{exclude[0]}' AND DATE '{exclude[1]}'"
    con.execute(f"CREATE OR REPLACE VIEW hourly AS SELECT * FROM read_parquet('{path}'){where}")


PATH_COLUMNS = """
  p.delivery_date, p.he, p.dst_flag, p.hour_start,
  k.da_final - s.da_final AS da_spread, k.rt_final - s.rt_final AS rt_spread,
  (k.rt_final - s.rt_final) - (k.da_final - s.da_final) AS dart,
  (k.rt_first - s.rt_first) - (k.da_first - s.da_first) AS dart_first,
  greatest(s.da_known_at, k.da_known_at, s.rt_known_at, k.rt_known_at) AS known_at,
  (s.rt_intervals = 4 AND k.rt_intervals = 4 AND s.da_final IS NOT NULL AND k.da_final IS NOT NULL)
    AS complete"""


def path_sql(path: PathSpec) -> str:
    """SELECT returning one row per hour for a path (spread = sink - source).

    Hours missing at either end appear with complete = false rather than disappearing.
    """
    return f"""
      SELECT '{path.name}' AS path, {PATH_COLUMNS}
      FROM (SELECT DISTINCT hour_start, delivery_date, he, dst_flag FROM hourly
            WHERE location IN ('{path.source}', '{path.sink}')) p
      LEFT JOIN hourly s ON s.location = '{path.source}' AND s.hour_start = p.hour_start
      LEFT JOIN hourly k ON k.location = '{path.sink}' AND k.hour_start = p.hour_start"""


def register_paths(con: duckdb.DuckDBPyConnection, paths: Sequence[PathSpec]) -> None:
    """Create table `path_hours` for the given paths."""
    sql = " UNION ALL ".join(path_sql(p) for p in paths)
    con.execute(f"CREATE OR REPLACE TABLE path_hours AS {sql}")
    con.execute("""UPDATE path_hours SET complete = false WHERE complete IS NULL""")


def register_decisions(
    con: duckdb.DuckDBPyConnection, days: Sequence[dt.date], hhmm: str, lead_days: int
) -> None:
    """Create table `decisions(delivery_date, t)` in UTC."""
    from .timeutil import decision_time

    con.execute("CREATE OR REPLACE TABLE decisions (delivery_date DATE, t TIMESTAMPTZ)")
    con.executemany(
        "INSERT INTO decisions VALUES (?, ?)", [(d, decision_time(d, hhmm, lead_days)) for d in days]
    )


def register_scarcity(
    con: duckdb.DuckDBPyConnection,
    hubs: Sequence[str],
    thresholds: Sequence[float],
    percentile: float,
    window_days: int,
    study_start: dt.date,
    min_obs: int = 30,
) -> None:
    """Create table `scarcity(target, delivery_date, he, dst_flag, hour_start, value, value_first, known_at)`.

    Needs `decisions`. Exceedance labels are RT - DA > X. The percentile label compares RT with
    the `percentile` of first-published RT for the same hour ending over the previous
    `window_days` delivery days, using only hours known before that day's decision time;
    it is NULL when fewer than `min_obs` such hours exist.
    """
    hub_list = ",".join(f"'{h}'" for h in hubs)
    parts = [
        f"""SELECT location || ':rt_da_gt_{x:g}' AS target, delivery_date, he, dst_flag, hour_start,
              CAST(rt_final - da_final > {x} AS DOUBLE) AS value,
              CAST(rt_first - da_first > {x} AS DOUBLE) AS value_first,
              greatest(rt_known_at, da_known_at) AS known_at
            FROM hourly WHERE location IN ({hub_list}) AND rt_intervals = 4 AND da_final IS NOT NULL"""
        for x in thresholds
    ]
    pct = f"{percentile * 100:g}"
    parts.append(f"""
      WITH h AS (SELECT * FROM hourly WHERE location IN ({hub_list}) AND rt_intervals = 4
                   AND delivery_date >= DATE '{study_start}'),
      thr AS (
        SELECT h.location, h.hour_start, quantile_cont(p.rt_first, {percentile}) AS q, count(*) AS n
        FROM h JOIN decisions d USING (delivery_date)
        JOIN h p ON p.location = h.location AND p.he = h.he
          AND p.delivery_date >= h.delivery_date - {window_days} AND p.delivery_date < h.delivery_date
          AND p.rt_known_at < d.t
        GROUP BY ALL)
      SELECT h.location || ':rt_gt_p{pct}' AS target, h.delivery_date, h.he, h.dst_flag, h.hour_start,
        CASE WHEN n >= {min_obs} THEN CAST(h.rt_final > q AS DOUBLE) END AS value,
        CASE WHEN n >= {min_obs} THEN CAST(h.rt_first > q AS DOUBLE) END AS value_first,
        h.rt_known_at AS known_at
      FROM h JOIN thr USING (location, hour_start)""")
    con.execute("CREATE OR REPLACE TABLE scarcity AS " + " UNION ALL ".join(f"({p})" for p in parts))
