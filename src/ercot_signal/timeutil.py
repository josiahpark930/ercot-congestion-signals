"""Central Prevailing Time to UTC conversion, including both DST days.

ERCOT conventions verified against real files for 2026-03-08 and 2026-11-01:
hour ending 3 does not exist in spring; in fall hour ending 2 appears twice, with
DSTFlag=Y marking the second (CST) occurrence.
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

CPT = ZoneInfo("America/Chicago")
UTC = dt.UTC


class NonexistentTime(ValueError):
    """Local time skipped by the spring DST change."""


def local_to_utc(naive: dt.datetime, *, repeated: bool = False) -> dt.datetime:
    """Convert naive CPT to UTC; `repeated` selects the second occurrence in fall.

    Raises NonexistentTime for skipped times, and ValueError if `repeated` is set on an
    unambiguous time.
    """
    if naive.tzinfo is not None:
        raise ValueError("expected a naive local time")
    first = naive.replace(tzinfo=CPT, fold=0)
    second = naive.replace(tzinfo=CPT, fold=1)
    ambiguous = first.utcoffset() != second.utcoffset()
    out = (second if repeated else first).astimezone(UTC)
    if out.astimezone(CPT).replace(tzinfo=None) != naive:
        raise NonexistentTime(f"{naive} does not exist in CPT")
    if repeated and not ambiguous:
        raise ValueError(f"{naive} is not a repeated hour")
    return out


def hours_of_day(day: dt.date) -> list[dt.datetime]:
    """UTC starts of every operating hour in a CPT day (23, 24 or 25 of them)."""
    start = local_to_utc(dt.datetime.combine(day, dt.time()))
    end = local_to_utc(dt.datetime.combine(day + dt.timedelta(days=1), dt.time()))
    return [start + dt.timedelta(hours=i) for i in range(int((end - start) / dt.timedelta(hours=1)))]


def hour_map(day: dt.date) -> list[tuple[int, str, dt.datetime]]:
    """Return (hour_ending, dst_flag, utc_start) for a day, using ERCOT's labels."""
    out: list[tuple[int, str, dt.datetime]] = []
    for start in hours_of_day(day):
        local = start.astimezone(CPT)
        out.append((local.hour + 1, "Y" if local.fold else "N", start))
    return out


def he_to_utc(day: dt.date, hour_ending: int, dst_flag: str = "N") -> dt.datetime:
    """UTC start of an ERCOT hour ending."""
    for he, flag, start in hour_map(day):
        if he == hour_ending and flag == dst_flag:
            return start
    raise NonexistentTime(f"{day} HE{hour_ending} DSTFlag={dst_flag}")


def decision_time(delivery: dt.date, hhmm: str, lead_days: int = 1) -> dt.datetime:
    """UTC decision instant for a delivery date."""
    t = dt.time.fromisoformat(hhmm)
    return local_to_utc(dt.datetime.combine(delivery - dt.timedelta(days=lead_days), t))
