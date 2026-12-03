import httpx
import pytest
from pydantic import SecretStr

from conftest import FETCHED  # noqa: F401
from ercot_signal.client import ErcotClient, ErcotError
from ercot_signal.config import Http, Secrets

SEC = Secrets(
    ercot_api_username=SecretStr("u"),
    ercot_api_password=SecretStr("pw-secret"),
    ercot_public_api_subscription_key=SecretStr("k"),
)


class Clock:
    def __init__(self):
        self.t, self.slept = 0.0, []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def make(handler, retries=3):
    c = Clock()
    cfg = Http(min_interval_s=2.0, max_retries=retries, timeout_s=5, bulk_docs=10)
    return ErcotClient(SEC, cfg, httpx.MockTransport(handler), c.sleep, c), c


def wrap(responses, calls):
    def h(req):
        if "b2clogin" in req.url.host:
            calls.append("login")
            return httpx.Response(200, json={"id_token": "t"})
        calls.append("api")
        return responses.pop(0)

    return h


def test_retries_then_succeeds_and_logs_in_once():
    calls = []
    c, clock = make(wrap([httpx.Response(429), httpx.Response(503), httpx.Response(200)], calls))
    assert c.request("GET", "x").status_code == 200
    assert calls == ["login", "api", "api", "api"]
    assert any(s >= 5 for s in clock.slept)


def test_spacing_between_requests():
    calls = []
    c, clock = make(wrap([httpx.Response(200), httpx.Response(200)], calls))
    c.request("GET", "x")
    c.request("GET", "x")
    assert clock.slept == [pytest.approx(2.0)]


def test_401_refreshes_once_then_fails():
    calls = []
    c, _ = make(wrap([httpx.Response(401), httpx.Response(401)], calls))
    with pytest.raises(ErcotError, match="401"):
        c.request("GET", "x")
    assert calls == ["login", "api", "login", "api"]


def test_client_error_not_retried_and_gives_up():
    calls = []
    c, _ = make(wrap([httpx.Response(404)], calls))
    with pytest.raises(ErcotError, match="404"):
        c.request("GET", "x")
    c, _ = make(wrap([httpx.Response(503)] * 4, []))
    with pytest.raises(ErcotError, match="gave up"):
        c.request("GET", "x")


def test_login_failure_does_not_leak_body():
    c, _ = make(lambda r: httpx.Response(400, text="echo pw-secret"))
    with pytest.raises(ErcotError) as e:
        c.request("GET", "x")
    assert "pw-secret" not in str(e.value)
    assert "pw-secret" not in repr(SEC)


def test_bulk_limit_is_learned(cat, cfg):
    """ERCOT's real 400 message for NP3-560-CD."""
    import datetime as dt
    import json

    from conftest import bulk_zip
    from ercot_signal import pipeline

    sizes = []

    def h(req):
        if "b2clogin" in req.url.host:
            return httpx.Response(200, json={"id_token": "t"})
        ids = json.loads(req.content)["docIds"]
        sizes.append(len(ids))
        if len(ids) > 2:
            msg = (
                f"The number of archives requested ({len(ids)}) exceeds"
                " the maximum number allowed for EMIL Product X (2)."
            )
            return httpx.Response(400, json={"message": msg})
        return httpx.Response(200, content=bulk_zip([(i, "a.csv", b"x") for i in ids]))

    c, _ = make(h)
    src = cfg.sources["load_fcst_fz"]
    one = cfg.model_copy(update={"sources": {"load_fcst_fz": src}})
    t = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    cat.add_docs([(i, src.emil_id, "n", t) for i in range(1, 6)])
    pipeline.fetch(cat, c, one)
    assert sizes == [5, 2, 2, 1]
    assert cat.unfetched(src.emil_id) == []


def test_listing_pages():
    import datetime as dt

    def h(req):
        if "b2clogin" in req.url.host:
            return httpx.Response(200, json={"id_token": "t"})
        p = int(req.url.params["page"])
        return httpx.Response(200, json={"_meta": {"totalPages": 2}, "archives": [{"docId": p}]})

    c, _ = make(h)
    t = dt.datetime(2026, 1, 1)
    assert [a["docId"] for a in c.list_docs("E", t, t)] == [1, 2]
