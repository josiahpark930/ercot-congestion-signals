# Stage 2: targets, benchmarks, frozen paths

## What was built

| Module | Purpose |
|---|---|
| `targets.py` | `build_hourly` turns the vintage store into one row per location per hour: DA and RT (mean of the four 15-minute SPPs, as a PTP settles), each as **first published** and **final**, with `known_at` (first instant the whole hour was public) and the RT interval count. Path rows (spread = sink - source), DART = RT spread - DA spread, and scarcity labels. |
| `benchmarks.py` | RT=DA (DART = 0), persistence (same HE on the latest day fully public at decision time, normally D-2), climatology (HE x calendar month, falling back to a trailing 60 days until the month has 14 public days). Reads only `value_first` of rows with `known_at < decision time`. |
| `metrics.py` | Pinball, skill, coverage, Brier, PR-AUC, Pearson (pure Python, tested). |
| `selection.py` | Train-only selection with rules fixed in `config/base.yaml` before results; report of every candidate; frozen list in `config/paths.yaml` (re-freezing needs `--force`). |
| `trials.py` | Append-only JSONL trial log (`data/trials.jsonl`), one entry per configuration run. |

Targets use final prices (corrections included). Benchmarks use first-published prices only, so a
correction can never leak into a forecast; at worst a benchmark is slightly less informed.
Corrections changed 129,050 RT and 16,908 DA location-hours, nearly all in January.

Scarcity targets (hubs HB_NORTH and HB_WEST): RT - DA > $50, > $100, and RT above the 95th
percentile of first-published RT for the same HE over the previous 90 days, using only hours public
at that day's decision time (NULL until 30 such hours exist).

## Selection (train = delivery days 2025-12-05 to 2026-04-30)

Rules (fixed before results): coverage >= 0.99; >= 30 separate days with an hour of |DART| >= $20;
>= 50% of large-move hours explained by one of the path's three most over-represented binding
constraints; cluster at |corr(DART)| > 0.7 keeping the highest-variance path; MVP forced in.

Frozen: core `HB_WEST->HB_NORTH`, `HB_SOUTH->HB_HOUSTON`, `HB_PAN->HB_NORTH`, `LZ_WEST->HB_WEST`;
resource node `ELMCRK_RN->HB_NORTH`. Full table: `reports/stage2_path_selection.md`.

Things to know:
- All four hub/zone candidates qualified and none correlate above 0.48, so the cluster rule removed nothing.
- **ELMCRK_RN was chosen by variance that is almost all one event.** Its DART sd is 77, but only 24 without
  2026-01-24 (a winter-storm morning when the node cleared about $1,900 in RT). It still has 60 large-move
  days and correlates only 0.13 with the MVP path. ABINDUST_RN is identical (same bus).
  Exploratory check, logged as a trial and not used: ranking by sd with each path's largest day removed
  puts OWF_OWF first (corr 0.70 with the MVP path, right at the cluster limit).
- Decision 2026-11-27: keep ELMCRK_RN as frozen (owner's choice after review).
- HB_SOUTH->HB_HOUSTON's sd is likewise 21.7 with the storm and 13.6 without it.
- The constraint-link check is weak: `E_PASP` is over-represented on almost every path, so it says
  "large moves happen when the system is stressed" more than "this constraint drives this path".
  No public shift factors are collected, so a path-specific link is not established.
- 238 of 1,091 resource nodes are "West-like" by the DA-basis rule; 231 have full history; the top 25 by
  DART variance were evaluated in full.

## Benchmarks on the training window

Climatology beats RT=DA by 14-30% in pinball loss on every path, and persistence loses by 52-75%.
**This does not show mispricing.** RT=DA is a single point (zero width), so any forecast with a spread
scores better on pinball. A fairer market benchmark for Stage 5 would be the DART distribution
re-centred on zero (market median plus a realistic spread). Climatology's q05-q95 band covers
81-85% of hours, not 90%.

Scarcity is rare: RT - DA > $100 occurs in 0.8-0.9% of train hours (26-29 hours). Climatology is the
reference for Brier skill; persistence is worse on Brier for every label.

## Tests

`tests/test_stage2.py` (15 tests): metric values; hourly mean, first vs final, `known_at`; spread
sign; incomplete hours flagged; fall DST labels; persistence uses the latest day public before the
decision; a late publication is excluded from persistence and climatology; climatology minimum and
month fallback; scarcity labels and their point-in-time percentile; lockbox guard; sticky freeze;
declustering; trial log. Whole suite: 77 pass; ruff and strict mypy clean.

## Not done or not verified

- No notebook. Selection is a script and a Markdown report, which avoids adding Jupyter.
- Benchmarks are scored on train only; nothing from May onward has been examined.
- The DST spring day has 23 hours and persistence returns nothing for HE3 targets from such a day.
- The trial log lives in `data/` (gitignored), so it is not versioned.
