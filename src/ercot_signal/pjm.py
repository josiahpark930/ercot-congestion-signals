"""Side project 4: PJM Data Miner 2 downloads for the registered screen (`config/side_pjm_constraints.yaml`).

Three feeds, stored one parquet file per feed and EPT month (named by its day range) under `data/derived/pjm/`
(resumable: finished files are skipped):
* `rt_marginal_value`: real-time binding constraints and shadow prices;
* `da_marginal_value`: day-ahead binding constraints and shadow prices;
* `load_frcstd_hist`: load forecasts with the time each was made.

Guards:
* only the registration's screen fetch window, unless the screen's scores file shows a pass, which
  opens the confirmation's window (2025) and nothing else;
* `check` reads each feed's metadata (field names, no data) and must pass before anything is fetched:
  the field names below come from Data Miner 2's labels and are confirmed there, not assumed;
* non-member rate limit: at most one request every `MIN_INTERVAL_S` seconds.

The API key is read from `.env` (`PJM_API_KEY`) and sent only as a request header; it is never logged.
PJM data is for internal use: nothing here leaves this machine.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import yaml

from . import log, sidescreen
from .config import Config
from .db import connect

REGISTRATION = Path("config/side_pjm_constraints.yaml")
BASE = "https://api.pjm.com/api/v1"
OUT_DIR = "derived/pjm"
CHECK_FILE = "derived/pjm/check.json"
SCORES = "derived/side_pjm_scores.json"
PAGE = 50_000
MIN_INTERVAL_S = 10.5  # non-members: 6 connections a minute
MAX_TRIES = 6


@dataclass(frozen=True)
class Feed:
    """One Data Miner 2 feed: the field the date filter applies to and the fields kept."""

    name: str
    filter_field: str
    fields: tuple[str, ...]


FEEDS = {
    "rt": Feed(
        "rt_marginal_value",
        "datetime_beginning_ept",
        (
            "datetime_beginning_utc",
            "datetime_beginning_ept",
            "monitored_facility",
            "contingency_facility",
            "shadow_price",
        ),
    ),
    "da": Feed(
        "da_marginal_value",
        "datetime_beginning_ept",
        (
            "datetime_beginning_utc",
            "datetime_beginning_ept",
            "monitored_facility",
            "contingency_facility",
            "shadow_price",
        ),
    ),
    "load": Feed(
        "load_frcstd_hist",
        "forecast_hour_beginning_ept",
        (
            "evaluated_at_utc",
            "forecast_hour_beginning_utc",
            "forecast_hour_beginning_ept",
            "forecast_area",
            "forecast_load_mw",
        ),
    ),
}


class NotAllowed(ValueError):
    """A request outside what the registration allows, or before the metadata check passed."""


def load_registration(path: Path = REGISTRATION) -> dict[str, Any]:
    """The registration."""
    reg: dict[str, Any] = yaml.safe_load(path.read_text())
    return reg


def screen_passed(cfg: Config) -> bool:
    """True once the screen's scores file records a passing gate."""
    p = cfg.data_dir / SCORES
    return p.exists() and bool(json.loads(p.read_text())["gate"]["pass"])


def check_range(cfg: Config, reg: dict[str, Any], start: dt.date, end: dt.date) -> None:
    """Refuse anything outside the screen's fetch window, or the confirmation's once the screen passed."""
    if start > end:
        raise NotAllowed(f"empty range {start} to {end}")
    f = reg["fetch"]
    if f["start"] <= start and end <= f["end"]:
        return
    c = reg["confirm"]["fetch"]
    if c["start"] <= start and end <= c["end"]:
        if screen_passed(cfg):
            return
        raise NotAllowed("the confirmation window may be fetched only after the screen passes")
    raise NotAllowed(f"{start} to {end} is outside the registered fetch windows")


def months(start: dt.date, end: dt.date) -> Iterator[tuple[dt.date, dt.date]]:
    """Calendar months covering start..end, clipped to it."""
    m = start.replace(day=1)
    while m <= end:
        nxt = (m + dt.timedelta(days=32)).replace(day=1)
        yield max(m, start), min(nxt - dt.timedelta(days=1), end)
        m = nxt


def date_filter(a: dt.date, b: dt.date) -> str:
    """Data Miner 2 range syntax over whole EPT days (as in the API guide: `MM/DD/YYYY HH:MM to ...`)."""
    return f"{a:%m/%d/%Y} 00:00 to {b:%m/%d/%Y} 23:59"


class Api:
    """Rate-limited Data Miner 2 client. `sleep` and `clock` are injectable for tests."""

    def __init__(
        self,
        key: str,
        http: httpx.Client | None = None,
        min_interval_s: float = MIN_INTERVAL_S,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not key:
            raise NotAllowed("PJM_API_KEY is not set in .env")
        self._http = http or httpx.Client(timeout=120)
        self._headers = {"Ocp-Apim-Subscription-Key": key, "Accept": "application/json"}
        self._gap = min_interval_s
        self._sleep, self._clock = sleep, clock
        self._last = -1e9

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """GET with the rate limit and retries on 429, 5xx and transport errors."""
        for attempt in range(MAX_TRIES):
            wait = self._last + self._gap - self._clock()
            if wait > 0:
                self._sleep(wait)
            self._last = self._clock()
            try:
                r = self._http.get(f"{BASE}/{path}", params=params, headers=self._headers)
            except httpx.TransportError as e:
                log.info("pjm_retry", path=path, error=type(e).__name__, attempt=attempt)
                self._sleep(30.0 * (attempt + 1))
                continue
            if r.status_code == 429 or r.status_code >= 500:
                log.info("pjm_retry", path=path, status=r.status_code, attempt=attempt)
                self._sleep(60.0 * (attempt + 1))
                continue
            if r.status_code in (401, 403):
                raise NotAllowed(f"PJM API refused the key (HTTP {r.status_code})")
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"PJM API: {path} failed after {MAX_TRIES} tries")


def _field_names(meta: Any) -> set[str]:
    """Field names from a metadata response.

    Data Miner 2 lists them as `columns[].fieldName` (the feed's own `name` sits beside them); other
    nestings with `name` + `type` are accepted as a fallback.
    """
    if isinstance(meta, dict) and isinstance(meta.get("columns"), list):
        return {c["fieldName"] for c in meta["columns"] if isinstance(c, dict) and "fieldName" in c}
    out: set[str] = set()
    if isinstance(meta, dict):
        if isinstance(meta.get("name"), str) and "type" in meta:
            out.add(meta["name"])
        for v in meta.values():
            out |= _field_names(v)
    elif isinstance(meta, list):
        for v in meta:
            out |= _field_names(v)
    return out


def check(cfg: Config, api: Api) -> dict[str, Any]:
    """Compare each feed's metadata field names with the ones used here; record the result.

    Reads metadata only (field names and types), never data rows.
    """
    res: dict[str, Any] = {"at": dt.datetime.now(dt.UTC).isoformat(), "feeds": {}}
    for key, f in FEEDS.items():
        names = _field_names(api.get(f"{f.name}/metadata"))
        need = {f.filter_field, *f.fields}
        res["feeds"][key] = {"feed": f.name, "missing": sorted(need - names), "available": sorted(names)}
    res["pass"] = all(not v["missing"] for v in res["feeds"].values())
    p = cfg.data_dir / CHECK_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(res, indent=1))
    log.info("pjm_check", passed=res["pass"], missing={k: v["missing"] for k, v in res["feeds"].items()})
    return res


def check_passed(cfg: Config) -> bool:
    """True if the last metadata check found every field."""
    p = cfg.data_dir / CHECK_FILE
    return p.exists() and bool(json.loads(p.read_text())["pass"])


def month_file(cfg: Config, key: str, a: dt.date, b: dt.date) -> Path:
    """Where one feed's rows for EPT days a..b are stored (named by the exact range)."""
    return cfg.data_dir / OUT_DIR / key / f"{a}_{b}.parquet"


def fetch_month(api: Api, f: Feed, a: dt.date, b: dt.date) -> list[dict[str, Any]]:
    """Every row of feed `f` for EPT days a..b, page by page."""
    rows: list[dict[str, Any]] = []
    start_row = 1
    while True:
        params = {
            f.filter_field: date_filter(a, b),
            "fields": ",".join(f.fields),
            "rowCount": PAGE,
            "startRow": start_row,
        }
        page = api.get(f.name, params)
        items = page.get("items", []) if isinstance(page, dict) else []
        rows += [{k: it.get(k) for k in f.fields} for it in items]
        total = page.get("totalRows") if isinstance(page, dict) else None
        if not items or len(items) < PAGE or (total is not None and len(rows) >= int(total)):
            break
        start_row += len(items)
    return rows


def save_month(path: Path, rows: list[dict[str, Any]], fields: tuple[str, ...]) -> None:
    """Write one month atomically (an empty month is stored too, so it is not fetched again)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_json = path.with_suffix(".jsonl.tmp")
    tmp = path.with_suffix(".parquet.tmp")
    with tmp_json.open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    con = connect()
    cols = ", ".join(f"'{c}': 'VARCHAR'" for c in fields)
    con.execute(
        f"COPY (SELECT * FROM read_json('{tmp_json}', format='newline_delimited', columns={{{cols}}}))"
        f" TO '{tmp}' (FORMAT parquet)"
    )
    os.replace(tmp, path)
    tmp_json.unlink()


def fetch(
    cfg: Config,
    api: Api,
    start: dt.date | None = None,
    end: dt.date | None = None,
    feeds: tuple[str, ...] = tuple(FEEDS),
) -> dict[str, int]:
    """Fetch every month of the registered window (default: the screen's) not already stored."""
    reg = load_registration()
    start = start or reg["fetch"]["start"]
    end = end or reg["fetch"]["end"]
    check_range(cfg, reg, start, end)
    if not check_passed(cfg):
        raise NotAllowed("run `pjm-check` first: the feed field names have not been confirmed")
    counts = {"fetched": 0, "skipped": 0, "rows": 0}
    for key in feeds:
        f = FEEDS[key]
        for a, b in months(start, end):
            out = month_file(cfg, key, a, b)
            if out.exists():
                counts["skipped"] += 1
                continue
            rows = fetch_month(api, f, a, b)
            save_month(out, rows, f.fields)
            counts["fetched"] += 1
            counts["rows"] += len(rows)
            log.info("pjm_month", feed=key, month=f"{a:%Y-%m}", rows=len(rows))
    log.info("pjm_fetched", **counts)
    return counts


def api_from(secrets: Any) -> Api:
    """The client, keyed from `.env`."""
    return Api(secrets.pjm_api_key.get_secret_value())


def clean(cfg: Config, *, yes: bool) -> list[Path]:
    """Derived files listed in the registration; deleted only with `yes`."""
    return sidescreen.clean(cfg, load_registration(), yes=yes)
