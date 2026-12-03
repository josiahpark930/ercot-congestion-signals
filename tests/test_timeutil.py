import datetime as dt
import itertools

import pytest

from conftest import utc
from ercot_signal.timeutil import (
    NonexistentTime,
    decision_time,
    he_to_utc,
    hour_map,
    hours_of_day,
    local_to_utc,
)

SPRING, FALL = dt.date(2026, 3, 8), dt.date(2026, 11, 1)


@pytest.mark.parametrize(("day", "n"), [(SPRING, 23), (FALL, 25), (dt.date(2026, 7, 1), 24)])
def test_day_lengths(day, n):
    h = hours_of_day(day)
    assert len(h) == n
    assert all(b - a == dt.timedelta(hours=1) for a, b in itertools.pairwise(h))


def test_spring_skips_he3():
    assert [x[0] for x in hour_map(SPRING)] == [1, 2, *range(4, 25)]
    assert he_to_utc(SPRING, 2) == utc(2026, 3, 8, 7)
    assert he_to_utc(SPRING, 4) == utc(2026, 3, 8, 8)
    with pytest.raises(NonexistentTime):
        he_to_utc(SPRING, 3)
    with pytest.raises(NonexistentTime):
        local_to_utc(dt.datetime(2026, 3, 8, 2, 30))


def test_fall_repeats_he2():
    assert he_to_utc(FALL, 2, "N") == utc(2026, 11, 1, 6)
    assert he_to_utc(FALL, 2, "Y") == utc(2026, 11, 1, 7)
    assert he_to_utc(FALL, 3) == utc(2026, 11, 1, 8)


def test_repeated_flag_rejected_elsewhere():
    with pytest.raises(ValueError, match="not a repeated hour"):
        local_to_utc(dt.datetime(2026, 7, 1, 1, 30), repeated=True)
    with pytest.raises(ValueError, match="naive"):
        local_to_utc(utc(2026, 1, 1))


@pytest.mark.parametrize(
    ("delivery", "expected"),
    [
        (dt.date(2026, 3, 8), utc(2026, 3, 7, 15, 40)),  # day before change: CST
        (dt.date(2026, 3, 9), utc(2026, 3, 8, 14, 40)),  # change day itself: CDT
        (dt.date(2026, 11, 1), utc(2026, 10, 31, 14, 40)),
        (dt.date(2026, 11, 2), utc(2026, 11, 1, 15, 40)),
    ],
)
def test_decision_time_across_dst(delivery, expected):
    assert decision_time(delivery, "09:40") == expected
