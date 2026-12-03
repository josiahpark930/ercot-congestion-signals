import datetime as dt
import json
from urllib.parse import parse_qs, urlparse

import duckdb
import httpx
import pytest

from ercot_signal import pjm

KEY = "test-key-not-real"


class Clock:
    def __init__(self):
        self.t = 0.0
        self.slept = []

    def sleep(self, s):
        self.slept.append(s)
        self.t += s

    def now(self):
        return self.t


def api_with(handler, clock=None):
    clock = clock or Clock()
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return pjm.Api(KEY, http=http, sleep=clock.sleep, clock=clock.now), clock


def metadata(feed):
    f = next(f for f in pjm.FEEDS.values() if f.name == feed)
    return {"columns": [{"fieldName": n, "dataType": "String"} for n in {f.filter_field, *f.fields}]}


def fake_api(rows_per_call=None, calls=None):
    """Metadata for every feed; data rows: one per EPT day in the filter range, per feed."""

    def handler(req):
        assert req.headers["Ocp-Apim-Subscription-Key"] == KEY and KEY not in str(req.url)
        path = urlparse(str(req.url)).path.split("/")[-2:]
        if path[-1] == "metadata":
            return httpx.Response(200, json=metadata(path[0]))
        feed = path[-1]
        f = next(f for f in pjm.FEEDS.values() if f.name == feed)
        q = {k: v[0] for k, v in parse_qs(urlparse(str(req.url)).query).items()}
        if calls is not None:
            calls.append((feed, q))
        a, b = (
            dt.datetime.strptime(x.strip(), "%m/%d/%Y %H:%M").date() for x in q[f.filter_field].split(" to ")
        )
        items = [
            {k: (f"{a + dt.timedelta(days=i)}T05:00:00" if "utc" in k else "1.5") for k in f.fields}
            for i in range((b - a).days + 1)
        ]
        start, n = int(q["startRow"]) - 1, int(q["rowCount"])
        return httpx.Response(200, json={"items": items[start : start + n], "totalRows": len(items)})

    return handler


def test_fetch_window_is_the_registered_screen_unless_the_screen_passed(cfg):
    reg = pjm.load_registration()
    pjm.check_range(cfg, reg, dt.date(2021, 12, 1), dt.date(2024, 12, 31))
    with pytest.raises(pjm.NotAllowed, match="after the screen passes"):
        pjm.check_range(cfg, reg, dt.date(2025, 1, 1), dt.date(2025, 1, 31))
    with pytest.raises(pjm.NotAllowed, match="outside"):
        pjm.check_range(cfg, reg, dt.date(2021, 11, 1), dt.date(2021, 12, 31))  # before the screen window
    with pytest.raises(pjm.NotAllowed, match="outside"):
        pjm.check_range(cfg, reg, dt.date(2026, 1, 1), dt.date(2026, 1, 31))
    p = cfg.data_dir / pjm.SCORES
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"gate": {"pass": False}}))
    with pytest.raises(pjm.NotAllowed):
        pjm.check_range(cfg, reg, dt.date(2025, 1, 1), dt.date(2025, 1, 31))
    p.write_text(json.dumps({"gate": {"pass": True}}))
    pjm.check_range(cfg, reg, dt.date(2024, 12, 1), dt.date(2025, 12, 31))


def test_months_and_filter_syntax():
    assert list(pjm.months(dt.date(2022, 1, 30), dt.date(2022, 3, 2))) == [
        (dt.date(2022, 1, 30), dt.date(2022, 1, 31)),
        (dt.date(2022, 2, 1), dt.date(2022, 2, 28)),
        (dt.date(2022, 3, 1), dt.date(2022, 3, 2)),
    ]
    assert (
        pjm.date_filter(dt.date(2022, 2, 1), dt.date(2022, 2, 28)) == "02/01/2022 00:00 to 02/28/2022 23:59"
    )


def test_api_needs_a_key_rate_limits_and_retries():
    with pytest.raises(pjm.NotAllowed, match="PJM_API_KEY"):
        pjm.Api("")
    seen = []

    def handler(req):
        seen.append(1)
        if len(seen) == 1:
            return httpx.Response(429)
        return httpx.Response(200, json={"ok": True})

    api, clock = api_with(handler)
    assert api.get("x") == {"ok": True}
    assert clock.slept[0] == 60.0  # backed off after the 429
    api.get("x")
    assert clock.slept[-1] == pytest.approx(pjm.MIN_INTERVAL_S)  # the next call waits its turn

    refused, _ = api_with(lambda req: httpx.Response(401))
    with pytest.raises(pjm.NotAllowed, match="refused the key"):
        refused.get("x")


def test_metadata_check_gates_the_fetch(cfg):
    api, _ = api_with(fake_api())
    with pytest.raises(pjm.NotAllowed, match="pjm-check"):
        pjm.fetch(cfg, api, dt.date(2022, 1, 1), dt.date(2022, 1, 3))

    def wrong(req):
        return httpx.Response(200, json={"columns": [{"fieldName": "something_else"}]})

    bad, _ = api_with(wrong)
    res = pjm.check(cfg, bad)
    assert not res["pass"] and "shadow_price" in res["feeds"]["rt"]["missing"]
    assert not pjm.check_passed(cfg)
    assert pjm.check(cfg, api)["pass"] and pjm.check_passed(cfg)


def test_fetch_pages_stores_by_range_and_resumes(cfg, monkeypatch):
    monkeypatch.setattr(pjm, "PAGE", 2)
    calls = []
    api, _ = api_with(fake_api(calls=calls))
    pjm.check(cfg, api)
    got = pjm.fetch(cfg, api, dt.date(2022, 1, 29), dt.date(2022, 2, 2), feeds=("rt", "load"))
    assert got == {"fetched": 4, "skipped": 0, "rows": 2 * (3 + 2)}
    assert {q["startRow"] for f, q in calls if f == "rt_marginal_value"} == {"1", "3"}  # paged
    f = pjm.month_file(cfg, "rt", dt.date(2022, 1, 29), dt.date(2022, 1, 31))
    rows = duckdb.connect().execute(f"SELECT * FROM '{f}' ORDER BY 1").fetchall()
    assert len(rows) == 3 and rows[0][-1] == "1.5"
    assert (
        pjm.fetch(cfg, api, dt.date(2022, 1, 29), dt.date(2022, 2, 2), feeds=("rt", "load"))["skipped"] == 4
    )
    full = pjm.fetch(cfg, api, dt.date(2022, 1, 1), dt.date(2022, 1, 31), feeds=("rt",))
    assert full["fetched"] == 1  # a partial month never stands in for the full one


def test_field_names_from_nested_metadata():
    meta = {
        "a": {"fields": [{"name": "x", "type": "Number"}, {"name": "y", "description": "d"}]},
        "name": "z",
    }
    assert pjm._field_names(meta) == {"x"}


def test_field_names_from_data_miner_columns():
    meta = {  # the shape api.pjm.com returns
        "name": "rt_marginal_value",
        "description": "feed",
        "columns": [{"fieldName": "shadow_price", "dataType": "Number", "description": "d"}],
    }
    assert pjm._field_names(meta) == {"shadow_price"}
