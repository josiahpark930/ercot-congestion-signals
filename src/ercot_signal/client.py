"""Rate-limited, retrying client for the ERCOT Public API archive."""

from __future__ import annotations

import datetime as dt
import random
import re
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx

from . import log
from .config import Http, Secrets

BASE = "https://api.ercot.com/api/public-reports"
TOKEN_URL = "https://ercotb2c.b2clogin.com/ercotb2c.onmicrosoft.com/B2C_1_PUBAPI-ROPC-FLOW/oauth2/v2.0/token"
CLIENT_ID = "fec253ea-0d06-4272-a5e6-b478baeecd70"  # ERCOT's public client id, not a secret
RETRY = {429, 500, 502, 503, 504}


class ErcotError(RuntimeError):
    """Request failed after retries."""


class BulkLimit(ErcotError):
    """Too many documents requested; `limit` is the product's maximum."""

    def __init__(self, limit: int) -> None:
        super().__init__(f"bulk limit is {limit}")
        self.limit = limit


class ErcotClient:
    """Minimal archive client: list documents and bulk-download them unmodified."""

    def __init__(
        self,
        secrets: Secrets,
        cfg: Http,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._s, self._cfg, self._sleep, self._clock = secrets, cfg, sleep, clock
        self._http = httpx.Client(
            timeout=cfg.timeout_s, transport=transport, headers={"User-Agent": "python-httpx"}
        )
        self._last = float("-inf")
        self._token = ""
        self._token_at = float("-inf")

    def _auth(self, *, force: bool = False) -> str:
        if force or self._clock() - self._token_at > 3000:
            r = self._http.post(
                TOKEN_URL,
                data={
                    "grant_type": "password",
                    "username": self._s.ercot_api_username.get_secret_value(),
                    "password": self._s.ercot_api_password.get_secret_value(),
                    "scope": f"openid {CLIENT_ID} offline_access",
                    "client_id": CLIENT_ID,
                    "response_type": "id_token",
                },
            )
            if r.status_code != 200:
                raise ErcotError(f"login failed: HTTP {r.status_code}")  # body may echo inputs
            j = r.json()
            self._token = j.get("id_token") or j["access_token"]
            self._token_at = self._clock()
        return self._token

    def request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        """Send one request with spacing, backoff and a single token refresh on 401."""
        refreshed = False
        last = ""
        for attempt in range(self._cfg.max_retries + 1):
            wait = self._cfg.min_interval_s - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
            try:
                headers = {
                    "Authorization": f"Bearer {self._auth()}",
                    "Ocp-Apim-Subscription-Key": self._s.ercot_public_api_subscription_key.get_secret_value(),
                }
                self._last = self._clock()
                r = self._http.request(method, f"{BASE}/{path}", headers=headers, **kw)
            except httpx.TransportError as e:
                last = type(e).__name__
            else:
                if r.status_code == 200:
                    return r
                last = f"HTTP {r.status_code}"
                if r.status_code == 401 and not refreshed:
                    refreshed = True
                    self._auth(force=True)
                    continue
                if r.status_code == 400 and (m := re.search(r"maximum number allowed.*?\((\d+)\)", r.text)):
                    raise BulkLimit(int(m.group(1)))
                if r.status_code not in RETRY:
                    raise ErcotError(f"{method} {path}: {last}")
            log.info("retry", path=path, attempt=attempt, reason=last)
            self._sleep(min(120.0, 5.0 * 2**attempt) * (1 + 0.1 * random.random()))
        raise ErcotError(f"{method} {path}: gave up after retries ({last})")

    def list_docs(self, emil_id: str, start: dt.datetime, end: dt.datetime) -> Iterator[dict[str, Any]]:
        """Yield archive entries posted in [start, end]; bounds are naive CPT as the API expects."""
        page = 1
        while True:
            j = self.request(
                "GET",
                f"archive/{emil_id}",
                params={
                    "size": 1000,
                    "page": page,
                    "postDatetimeFrom": start.isoformat(),
                    "postDatetimeTo": end.isoformat(),
                },
            ).json()
            yield from j.get("archives", [])
            if page >= j["_meta"]["totalPages"]:
                return
            page += 1

    def bulk(self, emil_id: str, doc_ids: list[int]) -> bytes:
        """Return the bulk zip for documents, byte-for-byte as served."""
        return self.request("POST", f"archive/{emil_id}/download", json={"docIds": doc_ids}).content
