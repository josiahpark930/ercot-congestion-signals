"""Data-quality gate, evaluated through the as_of view so it cannot see the future."""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass
from typing import Any

from .asof import AsOf
from .config import Config, DqRule
from .timeutil import hours_of_day


class DqBlocked(RuntimeError):
    """At least one blocking check failed; downstream must not run."""


@dataclass(frozen=True)
class Finding:
    """One failed check."""

    source: str
    check: str
    severity: str
    detail: str


def _window(rule: DqRule, delivery: dt.date) -> tuple[dt.datetime, dt.datetime, int] | None:
    if rule.window == "none":
        return None
    back = {"delivery_day": 0, "prior_day": 1, "two_days_prior": 2}[rule.window]
    h = hours_of_day(delivery - dt.timedelta(days=back))
    return h[0], h[-1] + dt.timedelta(hours=1), len(h) * 60 // rule.interval_min


def run(view: AsOf, cfg: Config, delivery: dt.date) -> list[Finding]:
    """Evaluate every rule; returns failures only."""
    out: list[Finding] = []
    for r in cfg.dq:

        def fail(check: str, detail: str, r: DqRule = r) -> None:
            out.append(Finding(r.source, check, r.severity, detail))

        last = view.latest_published(r.source, r.series)
        if last is None:
            fail("freshness", "no data")
            continue
        age = (view.t - last).total_seconds() / 60
        if age > r.max_age_min:
            fail("freshness", f"{age:.0f} min old, limit {r.max_age_min}")
        since = view.t - dt.timedelta(days=2)
        if n := view.duplicate_keys(r.source, since):
            fail("duplicates", f"{n} duplicated keys in two days")
        win = _window(r, delivery)
        if win is None:
            rows = [
                x for x in view.values(r.source, series=r.series, valid_from=since) if x["value"] is not None
            ]
        else:
            rows = view.values(
                r.source, series=r.series, locations=r.locations, valid_from=win[0], valid_to=win[1]
            )
            for loc in r.locations:
                n = sum(x["location"] == loc for x in rows)
                if n != win[2]:
                    tolerated = 0 < win[2] - n <= r.max_missing
                    msg = f"{loc}: {n} of {win[2]} intervals"
                    out.append(Finding(r.source, "completeness", "warn" if tolerated else r.severity, msg))
        bad = [x for x in rows if not (r.min <= x["value"] <= r.max)]
        if bad:
            fail("range", f"{len(bad)} values outside [{r.min}, {r.max}], e.g. {bad[0]['value']}")
    return out


def gate(view: AsOf, cfg: Config, delivery: dt.date) -> list[Finding]:
    """Return warnings; raise DqBlocked on any blocking failure."""
    found = run(view, cfg, delivery)
    block = [f for f in found if f.severity == "block"]
    if block:
        raise DqBlocked("; ".join(f"{f.source}/{f.check}: {f.detail}" for f in block))
    return found


def as_dicts(found: list[Finding]) -> list[dict[str, Any]]:
    """Serialisable findings."""
    return [asdict(f) for f in found]
