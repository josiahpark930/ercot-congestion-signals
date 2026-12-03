import datetime as dt

import pytest

from conftest import utc
from ercot_signal.catalog import Catalog, ImmutableError
from ercot_signal.pipeline import posted_utc

T = utc(2026, 2, 15, 15, 55, 12)


def published(cat: Catalog) -> dict[int, str]:
    return {r[0]: r[1][:19] for r in cat.db.execute("SELECT doc_id, published_at FROM docs")}


def test_late_document_is_not_backdated(cat):
    """Real case: the 2026-02-15 09:55 solar file was loaded after the 10:55 one."""
    cat.add_docs([(1193890889, "S", "a", utc(2026, 2, 15, 16, 55, 11)), (1193895404, "S", "b", T)])
    assert cat.assign_availability(6) == 1
    assert published(cat)[1193895404] == "2026-02-15T16:55:11"


def test_lift_applies_across_products(cat):
    cat.add_docs([(1, "RT", "a", T + dt.timedelta(minutes=10)), (2, "WIND", "b", T)])
    cat.assign_availability(6)
    assert published(cat)[2] == "2026-02-15T16:05:12"


def test_published_at_never_changes(cat):
    cat.add_docs([(5, "S", "a", T)])
    cat.assign_availability(6)
    cat.add_docs([(3, "S", "late-listed", T + dt.timedelta(hours=1))])
    cat.assign_availability(6)
    assert published(cat)[5] == "2026-02-15T15:55:12"


def test_implausible_lift_stops(cat):
    cat.add_docs([(1, "S", "a", T + dt.timedelta(hours=7)), (2, "S", "b", T)])
    with pytest.raises(ImmutableError, match="implausible"):
        cat.assign_availability(6)


def test_changed_post_time_is_an_error(cat):
    cat.add_docs([(1, "S", "a", T)])
    assert cat.add_docs([(1, "S", "a", T)]) == 0
    with pytest.raises(ImmutableError, match="post time changed"):
        cat.add_docs([(1, "S", "a", T + dt.timedelta(seconds=1))])


def test_raw_is_content_addressed_and_verified(cat):
    sha = cat.put_raw("x", b"abc", "u", T, ".bin")
    assert cat.put_raw("x", b"abc", "u", T + dt.timedelta(days=1), ".bin") == sha
    assert cat.db.execute("SELECT count(*) FROM raw").fetchone() == (1,)
    assert cat.db.execute("SELECT count(*) FROM fetches").fetchone() == (2,)
    p = next(cat.root.glob("raw/x/*/*.bin"))
    p.chmod(0o644)
    p.write_bytes(b"tampered")
    with pytest.raises(ImmutableError):
        cat.read_raw(sha)


def test_extra_hour_names_resolve_repeated_hour():
    n = posted_utc("2026-11-01T01:17:02.000", "SPPHLZNP6905_20261101_0115_csv")
    x = posted_utc("2026-11-01T01:17:02.000", "SPPHLZNP6905_20261101_0115_xhr_csv")
    assert x - n == dt.timedelta(hours=1)
