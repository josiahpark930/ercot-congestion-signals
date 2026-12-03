"""Validate the whole store: duplicates, leakage invariants, and the gate for every study day."""

import collections
import datetime as dt
import sys

from ercot_signal import dq
from ercot_signal.asof import AsOf
from ercot_signal.config import load_config
from ercot_signal.normalise import connect
from ercot_signal.timeutil import decision_time


def main() -> None:
    """Print a report."""
    cfg = load_config()
    con = connect()
    for kind, key in (
        ("vintage", "series, location, valid_start, published_at, version"),
        ("items", "item_id, published_at, version"),
    ):
        for d in sorted((cfg.data_dir / kind).glob("source=*")):
            # Grouping by month keeps memory bounded; a key has exactly one published_at month.
            n = dup = early = 0
            lift = "published_at < posted_at" if kind == "vintage" else "false"
            for m in sorted(d.glob("month=*")):
                r = con.execute(
                    f"""SELECT sum(c), sum(c - 1), sum(e) FROM (SELECT count(*) c, count_if({lift}) e
                    FROM read_parquet('{m}/*.parquet', hive_partitioning=false) GROUP BY {key})"""
                ).fetchone()
                n, dup, early = n + int(r[0]), dup + int(r[1]), early + int(r[2])
            print(
                f"{d.name:28} rows={n:>10} duplicate_keys={dup} published_before_posted={early}", flush=True
            )
    fails: dict[str, list[str]] = collections.defaultdict(list)
    ok = 0
    day = cfg.study_start
    last = dt.date.fromisoformat(sys.argv[1])
    total = (last - day).days + 1
    while day <= last:
        t = decision_time(day, cfg.decision.time, cfg.decision.lead_days)
        found = dq.run(AsOf(cfg.data_dir, t, cfg.text_gaps), cfg, day)
        ok += not any(f.severity == "block" for f in found)
        for f in found:
            fails[f"{f.severity} {f.source}/{f.check}"].append(f"{day} {f.detail}")
        day += dt.timedelta(days=1)
    print(f"gate: {ok} of {total} days pass")
    for k, v in sorted(fails.items()):
        print(k, len(v), v[:8])


if __name__ == "__main__":
    main()
