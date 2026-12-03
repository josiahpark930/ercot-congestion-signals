"""Benchmark forecasts every model must beat, built strictly from data known at decision time.

Input is a `series` table: key, delivery_date, he, dst_flag, hour_start, value (final, the
target), value_first (as first published) and known_at. Benchmarks read only value_first of
rows with known_at < the target day's decision time (`decisions` table).

* rt_eq_da     - the market: RT spread = DA spread, i.e. DART = 0 (DART targets only).
* persistence  - same hour ending on the latest delivery day fully known at decision time
                 (normally D-2 at a D-1 morning decision).
* climatology  - empirical mean and quantiles for the same hour ending and calendar month,
                 falling back to the same hour ending over a trailing window while the month
                 has fewer than `min_days` known days.
"""

from __future__ import annotations

from collections.abc import Sequence

import duckdb


def _qlist(quantiles: Sequence[float]) -> str:
    return "[" + ",".join(f"{q:g}" for q in quantiles) + "]"


def register_series_from_paths(con: duckdb.DuckDBPyConnection, study_start: str) -> None:
    """`series` over complete path hours (value = DART)."""
    con.execute(f"""CREATE OR REPLACE TABLE series AS
      SELECT path AS key, delivery_date, he, dst_flag, hour_start, dart AS value,
        dart_first AS value_first, known_at
      FROM path_hours WHERE complete AND delivery_date >= DATE '{study_start}'""")


def register_series_from_scarcity(con: duckdb.DuckDBPyConnection, study_start: str) -> None:
    """`series` over scarcity labels (value = 0/1)."""
    con.execute(f"""CREATE OR REPLACE TABLE series AS
      SELECT target AS key, delivery_date, he, dst_flag, hour_start, value, value_first, known_at
      FROM scarcity WHERE value IS NOT NULL AND delivery_date >= DATE '{study_start}'""")


def build(
    con: duckdb.DuckDBPyConnection,
    quantiles: Sequence[float],
    min_days: int,
    window_days: int,
    *,
    include_rt_eq_da: bool,
) -> None:
    """Create table `bench(key, delivery_date, he, dst_flag, hour_start, name, mean, q, n)`."""
    ql = _qlist(quantiles)
    zeros = "[" + ",".join("0.0" for _ in quantiles) + "]"
    con.execute(f"""
      CREATE OR REPLACE TABLE bench AS
      WITH tgt AS (SELECT s.key, s.delivery_date, s.he, s.dst_flag, s.hour_start, d.t
                   FROM series s JOIN decisions d USING (delivery_date)),
      hm AS (
        SELECT tgt.key, tgt.hour_start, count(DISTINCT p.delivery_date) AS n,
          avg(p.value_first) AS mean, quantile_cont(p.value_first, {ql}) AS q
        FROM tgt JOIN series p ON p.key = tgt.key AND p.he = tgt.he
          AND month(p.delivery_date) = month(tgt.delivery_date)
          AND p.delivery_date < tgt.delivery_date AND p.known_at < tgt.t
        GROUP BY ALL),
      fb AS (
        SELECT tgt.key, tgt.hour_start, count(DISTINCT p.delivery_date) AS n,
          avg(p.value_first) AS mean, quantile_cont(p.value_first, {ql}) AS q
        FROM tgt JOIN series p ON p.key = tgt.key AND p.he = tgt.he
          AND p.delivery_date >= tgt.delivery_date - {window_days}
          AND p.delivery_date < tgt.delivery_date AND p.known_at < tgt.t
        GROUP BY ALL),
      days AS (
        SELECT key, delivery_date, max(known_at) AS day_known, count(*) AS n FROM series GROUP BY ALL),
      full_days AS (
        SELECT * FROM days WHERE n = date_diff('hour',
          delivery_date::TIMESTAMP AT TIME ZONE 'America/Chicago',
          (delivery_date + 1)::TIMESTAMP AT TIME ZONE 'America/Chicago')),
      last_day AS (
        SELECT tgt.key, tgt.hour_start, max(f.delivery_date) AS prev_day
        FROM tgt JOIN full_days f ON f.key = tgt.key AND f.delivery_date < tgt.delivery_date
          AND f.day_known < tgt.t
        GROUP BY ALL),
      pers AS (
        SELECT tgt.key, tgt.hour_start, s.value_first AS v
        FROM tgt JOIN last_day l USING (key, hour_start)
        JOIN series s ON s.key = tgt.key AND s.delivery_date = l.prev_day AND s.he = tgt.he
          AND s.dst_flag = 'N')
      SELECT tgt.key, tgt.delivery_date, tgt.he, tgt.dst_flag, tgt.hour_start, 'climatology' AS name,
        CASE WHEN hm.n >= {min_days} THEN hm.mean ELSE fb.mean END AS mean,
        CASE WHEN hm.n >= {min_days} THEN hm.q ELSE fb.q END AS q,
        CASE WHEN hm.n >= {min_days} THEN hm.n ELSE fb.n END AS n
      FROM tgt LEFT JOIN hm USING (key, hour_start) LEFT JOIN fb USING (key, hour_start)
      WHERE coalesce(hm.n, 0) >= {min_days} OR coalesce(fb.n, 0) >= {min_days}
      UNION ALL
      SELECT tgt.key, tgt.delivery_date, tgt.he, tgt.dst_flag, tgt.hour_start, 'persistence', v,
        list_transform({ql}, lambda x: v), 1
      FROM tgt JOIN pers USING (key, hour_start)
      {
        ""
        if not include_rt_eq_da
        else f'''UNION ALL
      SELECT key, delivery_date, he, dst_flag, hour_start, 'rt_eq_da', 0.0, {zeros}, 0 FROM tgt'''
    }
    """)
