"""The one DuckDB connection setup shared by collection and modelling code."""

from __future__ import annotations

import duckdb


def connect() -> duckdb.DuckDBPyConnection:
    """DuckDB connection pinned to UTC and modest memory."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'; SET memory_limit='3GB'; SET preserve_insertion_order=false")
    return con
