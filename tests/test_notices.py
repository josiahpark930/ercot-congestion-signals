import datetime as dt
import json

import httpx
import pytest

from conftest import utc
from ercot_signal import notices
from ercot_signal.asof import AsOf
from ercot_signal.normalise import ParseError

LIST = """<table><tr><th>Date</th></tr>
<tr>
  <td>11/25/2026</td>
  <td><a href="/services/comm/mkt_notices/W-A112526-01" title="W-A112526-01 Update GTC &amp; limits" rel="noopener">x</a></td>
</tr>
<tr>
  <td>11/23/2026</td>
  <td><a href="/services/comm/mkt_notices/M-B082126-03" title="M-B082126-03 Workshop" rel="noopener">y</a></td>
</tr></table>"""


def page(sent="11/25/26, 10:03 AM", body="ERCOT has completed updated GTC studies.\n WORKSHOP DETAILS: none"):
    return f"""<html><div id="mainContainer"><script>var x=1;</script><p>To: list</p><p>Sent: {sent}</p>
<p>Subject: W-A112526-01 Update</p><p>NOTICE DATE: November 25, 2026</p>
<p>NOTICE TYPE: W-A112526-01 Operations</p><p>SHORT DESCRIPTION: Update GTC</p>
<p>INTENDED AUDIENCE: ERCOT Market Participants</p><p>DAYS AFFECTED: December 2, 2026</p>
<p>LONG DESCRIPTION: {body}</p></div></html>"""


def test_parse_list():
    rows = notices.parse_list(LIST)
    assert [r["notice_id"] for r in rows] == ["W-A112526-01", "M-B082126-03"]
    assert rows[0]["title"] == "W-A112526-01 Update GTC & limits" and rows[0]["list_date"] == "11/25/2026"


def test_parse_notice_fields_and_cpt_time():
    p = notices.parse_notice(page(), "W-A112526-01")
    assert p["sent"] == utc(2026, 11, 25, 16, 3)  # 10:03 CST
    assert p["fields"]["NOTICE TYPE"] == "W-A112526-01 Operations"
    assert p["fields"]["DAYS AFFECTED"] == "December 2, 2026"
    assert p["fields"]["LONG DESCRIPTION"] == "ERCOT has completed updated GTC studies."
    summer = notices.parse_notice(page(sent="7/01/26, 4:30 PM"), "x")["sent"]
    assert summer == utc(2026, 7, 1, 21, 30)  # 16:30 CDT
    with pytest.raises(ParseError):
        notices.parse_notice("<div id='mainContainer'>no time</div>", "x")


def test_capture_is_point_in_time_and_resumable(cat, cfg):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        if "/archives" in req.url.path:
            cat_ = req.url.params["category"]
            if cat_ == "":
                return httpx.Response(
                    200, text=LIST.replace("W-A112526-01", "R-A112526-01")
                )  # uncategorised one
            return httpx.Response(200, text=LIST if cat_ == "Operations" else "<table></table>")
        if req.url.path.endswith("M-B082126-03"):
            return httpx.Response(200, text=page(sent="11/23/26, 9:15 AM"))
        return httpx.Response(200, text=page())

    http = httpx.Client(transport=httpx.MockTransport(handler))
    now = utc(2026, 11, 27, 12)
    out = notices.capture(
        cat, dt.date(2026, 11, 1), dt.date(2026, 11, 27), now, pause=0, http=http, sleep=lambda s: None
    )
    assert out == {"listed": 3, "fetched": 3, "failed": 0, "already_had": 0}
    items = AsOf(cfg.data_dir, utc(2026, 11, 24)).items("market_notices")
    assert [i["item_id"] for i in items] == ["M-B082126-03"]  # the 11/25 notice is not yet public
    assert json.loads(items[0]["attrs"])["category"] == "Operations"
    later = {
        i["item_id"]: json.loads(i["attrs"])["category"]
        for i in AsOf(cfg.data_dir, utc(2026, 11, 26)).items("market_notices")
    }
    assert later == {"M-B082126-03": "Operations", "W-A112526-01": "Operations", "R-A112526-01": "none"}
    n_pages = sum("/archives" not in c for c in calls)
    again = notices.capture(
        cat, dt.date(2026, 11, 1), dt.date(2026, 11, 27), now, pause=0, http=http, sleep=lambda s: None
    )
    assert again["fetched"] == 0 and again["already_had"] == 3
    assert sum("/archives" not in c for c in calls) == n_pages  # no notice page fetched twice


def test_listing_retries_a_timeout():
    seen = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if "/archives" in req.url.path and seen["n"] == 0:
            seen["n"] += 1
            raise httpx.ReadTimeout("slow", request=req)
        return httpx.Response(200, text="<table></table>")

    waits = []
    rows = notices.list_all(
        httpx.Client(transport=httpx.MockTransport(handler)),
        dt.date(2026, 11, 1),
        dt.date(2026, 11, 2),
        0,
        sleep=waits.append,
    )
    assert rows == [] and 5 in waits  # one backoff, then it carried on
