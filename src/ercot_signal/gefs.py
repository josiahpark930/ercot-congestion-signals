"""NOAA GEFS ensemble mean and spread over Texas, as posted before each decision (side project W1).

For delivery day D the run is D-1's 06z (leads f024..f048), or D-1's 00z (f030..f054) if 06z was not
posted before the decision time. A run's posting time is the latest S3 `Last-Modified` of its index
files; only runs posted strictly before the decision count. Each GRIB field is fetched by byte range
using its `.idx` and cut to a Texas box in memory. Only the box is stored, one small `.npz` per day.
The full global files never touch the disk.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import io
import json
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from . import log
from .config import Config, DateSpan
from .events import check_window
from .timeutil import decision_time

OUT_DIR = "weather/gefs"
BOX = (25.5, 36.5, 253.0, 266.5)  # lat min, lat max, lon min, lon max (degrees east, 0..360)
LEADS = {"06": range(24, 49, 3), "00": range(30, 55, 3)}


class NotPosted(RuntimeError):
    """No usable run was posted before the decision."""


def _url(bucket: str, product: str, run_day: dt.date, run: str, file: str, lead: int) -> str:
    if product != "pgrb2ap5":
        raise ValueError(f"only pgrb2ap5 is registered, not {product}")
    kind = "pgrb2a.0p50"
    return f"{bucket}/gefs.{run_day:%Y%m%d}/{run}/atmos/{product}/{file}.t{run}z.{kind}.f{lead:03d}"


def _get(http: httpx.Client, url: str, tries: int = 5, **kw: Any) -> httpx.Response:
    for i in range(tries):
        try:
            r = http.get(url, **kw)
            if r.status_code in (429, 500, 502, 503, 504):
                raise httpx.HTTPStatusError("retry", request=r.request, response=r)
            r.raise_for_status()
            return r
        except (httpx.TransportError, httpx.HTTPStatusError):
            if i == tries - 1:
                raise
            time.sleep(2**i)
    raise AssertionError("unreachable")


def posted_at(http: httpx.Client, reg: dict[str, Any], run_day: dt.date, run: str) -> dt.datetime | None:
    """Latest Last-Modified of the run's last-step index files (None if missing)."""
    src = reg["source"]
    out = []
    for file in src["files"]:
        r = http.head(_url(src["bucket"], src["product"], run_day, run, file, LEADS[run][-1]) + ".idx")
        if r.status_code != 200 or "last-modified" not in r.headers:
            return None
        out.append(email.utils.parsedate_to_datetime(r.headers["last-modified"]))
    return max(out)


def choose_run(
    http: httpx.Client, reg: dict[str, Any], delivery: dt.date, t: dt.datetime
) -> tuple[dt.date, str, dt.datetime]:
    """The preferred run posted strictly before the decision time `t`."""
    run_day = delivery - dt.timedelta(days=1)
    for run in reg["source"]["runs"]:
        p = posted_at(http, reg, run_day, run)
        if p is not None and p < t:
            return run_day, run, p
    raise NotPosted(f"no GEFS run for {delivery} posted before {t}")


def _ranges(idx: str, fields: Sequence[dict[str, str]]) -> dict[str, tuple[int, int | None]]:
    rows = [line.split(":") for line in idx.splitlines() if line]
    out: dict[str, tuple[int, int | None]] = {}
    for f in fields:
        for i, r in enumerate(rows):
            if r[3] == f["name"] and r[4] == f["level"]:
                end = int(rows[i + 1][1]) - 1 if i + 1 < len(rows) else None
                out[f["name"]] = (int(r[1]), end)
                break
        else:
            raise KeyError(f"{f['name']} {f['level']} not in index")
    return out


def _box(message: bytes) -> np.ndarray:
    import eccodes

    g = eccodes.codes_new_from_message(message)
    try:
        ni, nj = eccodes.codes_get(g, "Ni"), eccodes.codes_get(g, "Nj")
        lat0 = eccodes.codes_get(g, "latitudeOfFirstGridPointInDegrees")
        lon0 = eccodes.codes_get(g, "longitudeOfFirstGridPointInDegrees")
        dx = eccodes.codes_get(g, "iDirectionIncrementInDegrees")
        vals = eccodes.codes_get_values(g).reshape(nj, ni)
    finally:
        eccodes.codes_release(g)
    lats, lons = lat0 - dx * np.arange(nj), lon0 + dx * np.arange(ni)
    sel = np.ix_((lats >= BOX[0]) & (lats <= BOX[1]), (lons >= BOX[2]) & (lons <= BOX[3]))
    out: np.ndarray = vals[sel].astype(np.float32)
    return out


def box_coords(dx: float = 0.5) -> tuple[np.ndarray, np.ndarray]:
    """Latitudes (north to south) and longitudes (-180..180) of the stored box."""
    lats = np.arange(BOX[1], BOX[0] - 1e-9, -dx)
    lons = np.arange(BOX[2], BOX[3] + 1e-9, dx) - 360.0
    return lats, lons


def fetch_day(http: httpx.Client, reg: dict[str, Any], delivery: dt.date, t: dt.datetime) -> dict[str, Any]:
    """Texas boxes of every registered field, file and lead for `delivery`, from a run posted before `t`."""
    src = reg["source"]
    run_day, run, posted = choose_run(http, reg, delivery, t)
    arrays: dict[str, np.ndarray] = {}
    for file in src["files"]:
        for lead in LEADS[run]:
            url = _url(src["bucket"], src["product"], run_day, run, file, lead)
            for name, (a, b) in _ranges(_get(http, url + ".idx").text, src["fields"]).items():
                rng = f"bytes={a}-{'' if b is None else b}"
                arrays[f"{file}:{name}:{lead}"] = _box(_get(http, url, headers={"Range": rng}).content)
    meta = {"delivery": str(delivery), "run_day": str(run_day), "run": run, "posted_at": posted.isoformat()}
    return {"meta": meta, "arrays": arrays}


def save(path: Path, got: dict[str, Any]) -> None:
    """One compressed .npz per day (arrays plus a JSON meta string)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    np.savez_compressed(buf, __meta__=np.array(json.dumps(got["meta"])), **got["arrays"])
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(buf.getvalue())
    tmp.replace(path)


def load_day(path: Path) -> dict[str, Any]:
    """Inverse of `save`."""
    z = np.load(path, allow_pickle=False)
    return {"meta": json.loads(str(z["__meta__"])), "arrays": {k: z[k] for k in z.files if k != "__meta__"}}


def fetch(
    cfg: Config,
    reg: dict[str, Any],
    start: dt.date,
    end: dt.date,
    workers: int = 6,
    *,
    after_final_test: bool = False,
) -> dict[str, int]:
    """Fetch every delivery day in start..end not already stored (resumable); never protected windows."""
    check_window(cfg, start, end, after_final_test=after_final_test)
    out_dir = cfg.data_dir / OUT_DIR
    days = [d for d in DateSpan(start=start, end=end).days() if not (out_dir / f"{d}.npz").exists()]
    counts = {"fetched": 0, "not_posted": 0, "failed": 0}

    def one(d: dt.date) -> str:
        t = decision_time(d, cfg.decision.time, cfg.decision.lead_days)
        with httpx.Client(timeout=60, headers={"User-Agent": "python-httpx"}) as http:
            try:
                save(out_dir / f"{d}.npz", fetch_day(http, reg, d, t))
                return "fetched"
            except NotPosted:
                return "not_posted"
            except (httpx.HTTPError, KeyError) as e:
                log.info("gefs_day_failed", day=str(d), error=f"{type(e).__name__}: {e}")
                return "failed"

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, res in enumerate(ex.map(one, days)):
            counts[res] += 1
            if i % 20 == 0:
                log.info("gefs_progress", done=i + 1, of=len(days), **counts)
    log.info("gefs_fetched", **counts)
    return counts
