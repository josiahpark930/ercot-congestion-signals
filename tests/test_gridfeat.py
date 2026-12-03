import datetime as dt
import json
import math

from conftest import utc
from ercot_signal import gridfeat
from ercot_signal.features import Key

T = utc(2026, 6, 14, 14, 40)
D = dt.date(2026, 6, 15)
NODES = {
    "MGSES_CT123": "West",
    "MGSES_CT456": "West",
    "ODESW_RN": "West",
    "THW_ALL": "Houston",
    "AMB_A": "North",
    "AMB_B": "South",
}
KEYS = [
    Key("HB_WEST->HB_NORTH", "HB_NORTH", "HB_WEST"),
    Key("HB_SOUTH->HB_HOUSTON", "HB_HOUSTON", "HB_SOUTH"),
]
ZONES = {
    "HB_WEST->HB_NORTH": ["West", "FarWest", "North"],
    "HB_SOUTH->HB_HOUSTON": ["South", "Houston", "Coast"],
}


class FakeAsOf:
    def __init__(self, values, items=()):
        self._v, self._i = values, list(items)

    def values(self, source, series=None, valid_from=None, valid_to=None, **_):
        return [
            r
            for r in self._v.get(source, [])
            if r["published_at"] < T and valid_from <= r["valid_start"] < valid_to
        ]

    def items(self, source, published_from=None, **_):
        return [i for i in self._i if i["published_at"] < T and i["published_at"] >= published_from]


def ruc(loc, v, pub, start):
    return {"location": loc, "value": v, "published_at": pub, "valid_start": start}


def test_station_zone():
    assert gridfeat.station_zone("MGSES", NODES) == "West"
    assert gridfeat.station_zone("AMB", NODES) is None  # AMB_A and AMB_B: two zones, ambiguous
    assert gridfeat.station_zone("AMB_A", NODES) == "North"
    assert gridfeat.station_zone("XYZ", NODES) is None  # unknown station
    assert gridfeat.station_zone("", NODES) is None


def test_ruc_uses_only_the_latest_run_before_t():
    h = utc(2026, 6, 14, 20)
    old, new, future = utc(2026, 6, 14, 12), utc(2026, 6, 14, 13), T
    vals = {
        "ruc_constraints_hourly": [
            ruc("C1|K|MGSES|CATSW", 10.0, old, h),  # dropped by the next run: must not count
            ruc("C2|K|MGSES|CATSW", 5.0, new, h),
            ruc("C3|K|THW|XYZ", 0.0, new, h),
            ruc("C4|K|THW|XYZ", 99.0, future, h),  # published at t: invisible
        ]
    }
    f = gridfeat.ruc_features(FakeAsOf(vals), T, D, NODES, KEYS, ZONES)
    w, s = f["HB_WEST->HB_NORTH"], f["HB_SOUTH->HB_HOUSTON"]
    assert (w["hruc_n"], w["hruc_zone_n"], w["hruc_violation_mw"]) == (2, 1, 5.0)
    assert s["hruc_zone_n"] == 1
    assert math.isnan(w["wruc_d_n"])  # no weekly run before t


def note(text, pub, days=""):
    return {"text": text, "published_at": pub, "attrs": json.dumps({"days_affected": days})}


def test_notice_classes_zones_and_effective_dates():
    items = [
        note(
            "Update Generic Limits for the Panhandle Generic Transmission Constraint (GTC)",
            utc(2026, 6, 10),
            "June 12, 2026",
        ),
        note(
            "Update GTC guidelines for the Greater Valley Area (Valley Export)",
            utc(2026, 6, 13),
            "June 20, 2026",
        ),
        note("Stale Shift Factors and Constraints in SCED", utc(2026, 6, 12)),
        note("SCED will be unavailable during the release", utc(2026, 6, 12)),  # routine: not a data issue
        note("Proposal to add an EAP at MGSES 345 kV", utc(2026, 6, 1)),
        note("Planned Maintenance Outage - Retail", utc(2026, 6, 13)),
        note("Update GTC for West Texas", T),  # published at t: invisible
    ]
    f = gridfeat.notice_features(FakeAsOf({}, items), T, D, NODES, KEYS, ZONES)
    w, s = f["HB_WEST->HB_NORTH"], f["HB_SOUTH->HB_HOUSTON"]
    assert w["ntc_gtc_14d"] == 2 and w["ntc_gtc_zone_14d"] == 0  # Panhandle, Valley: neither is West/North
    assert s["ntc_gtc_zone_14d"] == 1  # Valley -> South
    assert w["ntc_cmp_14d"] == 1 and w["ntc_cmp_zone_14d"] == 1  # MGSES station -> West
    assert w["ntc_sced_issue_7d"] == 1
    assert w["ntc_effective_near_d"] == 1  # June 12 is 3 days before D; June 20 is after
