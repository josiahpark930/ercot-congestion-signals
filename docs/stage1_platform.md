# Stage 1: point-in-time platform (2026-11-25)

## Built
| Module | Role |
|---|---|
| `client.py` | Login, rate limit, retries with backoff, paged listing, bulk download with learned per-product caps |
| `catalog.py` | Immutable content-addressed raw store (SHA-256, read-only) and SQLite document catalog |
| `normalise.py` | Parsers to vintaged parquet via DuckDB; fail closed on unmappable times |
| `asof.py` | Only read path: strictly `published_at < decision_time`; every result rechecked |
| `dq.py` | Freshness, completeness, range, duplicates; blocks or warns |
| `pipeline.py`, `cli.py` | `archive`, `normalise`, `rebuild`, `check`, `daily`, `import-stage0`; lock file, webhook alert |
| `timeutil.py` | CPT to UTC, hour-ending mapping, decision time |

Key = (source, series, location, valid_start/valid_end, published_at, version = ERCOT document id).
Originals and corrections are separate vintages of the same key. Fetch time is stored separately.

## Results
- 62 tests pass; ruff and strict mypy clean. Fixtures are real ERCOT documents (rows trimmed).
- Dec 3, 2025 to Nov 25, 2026 backfilled: about 112,000 documents listed, 1.4 GB raw, 350 MB vintaged, 157M value rows.
- Zero duplicate keys in value data; no row has `published_at` earlier than its post time.
- Gate at the 09:40 cut passes on 355 of 355 delivery days. Two settings were changed after seeing
  findings: `dam_shadow` max to 100,000 (real values to 28,947 on Jan 26), and one missing RT interval per day
  is a warning, not a block. Warnings: 5 days with 95 of 96 RT intervals; stale SCED on May 23.
- Four RT intervals are missing outright: Dec 4 23:45, Jan 8 15:30, Jun 4 15:30, Jul 9 15:30 (CPT).
- Re-running with no new data adds nothing; a crash between write and ledger does not duplicate.

## Data findings
1. **Post time is not always availability.** Some files were loaded up to ~70 minutes after their stated post
   time. `published_at = max(post time, post times of all lower document ids)`; ~12,500 documents lifted,
   mostly by minutes. Assumes ids are issued in load order. This is a conservative inference, not ERCOT documentation.
2. `_xhr` in file names marks the repeated fall hour.
3. Regional solar files label 01:00-02:00 on the spring DST day HE3; relabelled only when HE2 is absent.
4. RT load-zone and DC-tie prices appear twice (regular and energy-weighted): series `spp` and `spp_ew`.
5. Bulk download caps are per product (50 for several).

## Limits
- Not normalised, raw only: NP3-561 (redundant with NP3-565 in-use rows), NP4-732, NP4-737, NP3-233 (no DST flag).
  NP3-565 keeps only ERCOT's in-use model; other models remain in raw.
- Corrections: only settlement point prices are downloaded.
- Ops messages: 33-day gap (`text_gaps`). Message edits before our first capture cannot be detected.
- Market Notices are not collected; bulk listing is unsolved.
- Outage timestamps carry no DST flag; the first occurrence is assumed. Missing: Mar 9 and Oct 6 reports.
- SCED: missing files could mean nothing bound or nothing posted; unresolved, so warn only.
- NP4-190/NP6-905 values were not cross-checked against ERCOT's yearly history files.
- CI workflow is written but has never run (no GitHub). Webhook delivery is untested.
- Nothing is scheduled. `deploy/crontab.example` needs a host.
