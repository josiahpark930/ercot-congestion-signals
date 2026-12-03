# Stage 3: fundamentals model and walk-forward

## What was built

| Module | Purpose |
|---|---|
| `features.py` | 40 features per (path or hub, delivery hour), built per decision time (09:40 CPT D-1) through `AsOf`. Covers: latest load, wind and solar forecasts and their 24-hour revisions; system and West net load, hourly ramp, evening ramp, daily max net load and min wind; D-1 DAM binding count and shadow sum for the same hour; SCED binding in the 6 hours before the decision; lagged DART, DA and RT spreads (same HE, 7-day mean and sd, D-1 DA spread, the last 6 public RT hours); and calendar (HE, weekday, month, holiday or weekend). Prices are first-published only, with `known_at` < decision time. |
| `models.py` | LightGBM quantile (primary; 7 levels, rearranged so quantiles never cross), two-part tail model (P(DART >= +$20), P(DART <= -$20), median overshoot), ridge mean plus residual quantiles (sanity check), quantile regression forest (reference), LightGBM and logistic classifiers for scarcity. Monotone constraints are used for scarcity only (net load and load +, wind and solar -). For DART the sign isn't physically clear, because the DA price already prices fundamentals. |
| `walkforward.py` | Expanding window from Dec 5, 2025, monthly retraining, test months May–Aug 2026. Training rows end 3 days before the month, and their targets must be public before the month's first decision. Refuses any fold that reaches the lockbox. Writes predictions, scores, the report and a trial-log entry. |

New dependencies: numpy, lightgbm, scikit-learn (approved), plus Homebrew `libomp`, which LightGBM needs on macOS.
Hyperparameters are fixed in `config/base.yaml` and were **not tuned** on the test months.
Run: `ercot-signal build-features` and then `ercot-signal walkforward` (~7 minutes). A second run gave identical results.

## Results (2,950 test hours per path; report: `reports/stage3_walkforward.md`)

The fair market benchmark is `market_dist`: climatology's DART spread re-centred so its median is 0. It is fairer than RT=DA, which is a single point and is beaten by any forecast with spread.

| path | LightGBM pinball | market_dist | skill | QRF | ridge |
|---|---|---|---|---|---|
| HB_WEST->HB_NORTH | 1.575 | 1.373 | -15% | 1.722 | 1.664 |
| HB_SOUTH->HB_HOUSTON | 1.459 | 1.183 | -23% | 1.496 | 1.767 |
| HB_PAN->HB_NORTH | 1.572 | 1.339 | -17% | 1.708 | 1.749 |
| LZ_WEST->HB_WEST | 0.979 | 1.037 | **+6%** (all four months) | 1.039 | 1.120 |
| ELMCRK_RN->HB_NORTH | 2.555 | 1.644 | -55% | 2.371 | 4.655 |

- **Fundamentals don't beat the market's median on 4 of 5 paths.** The only exception is LZ_WEST->HB_WEST, which wins in every month. Every model beats plain RT=DA, but that comparison is not meaningful.
- **Large-move days:** LightGBM is about level with market_dist. It is slightly better on HB_PAN and LZ_WEST, and worse elsewhere.
- **Quantiles are noisy:** 27–52% of test rows had crossing raw quantiles before sorting.
- **ELMCRK_RN is the worst case.** Training on the January storm makes the models expect large moves that didn't recur.
- **Tail model:** no better than the training-period event rate (Brier skill -22% to +2%).
- **Scarcity: the ranking is useful, the calibration is not.** For RT-DA > $50 and RT > p95, LightGBM's PR-AUC is 1.4–3x climatology's, but its probabilities are far too high. HB_NORTH hours given 0.5–1.0 saw the RT > p95 event 13% of the time. As a result, Brier is 5–17% worse than climatology.

This is what the thesis predicts if public fundamentals are already priced at the DAM deadline. Stage 4 (text features) is the real test. Stage 5 should therefore compare against `market_dist`, not RT=DA.

## Tests

`tests/test_stage3.py` (11 tests) covers:
- weighted quantiles;
- LightGBM determinism and non-crossing;
- monotone constraints (rejects unknown names, holds on a grid);
- QRF on a step function;
- ridge, two-part and logistic fallbacks;
- folds (purge dates, lockbox guard);
- the training split excludes rows purged by date and targets published at or after the cutoff;
- point-in-time features: a forecast published exactly at the decision time is ignored; the revision uses the vintage from 24 hours earlier; RT for D-1 HE12, not yet public, is skipped in favour of D-2; missing data stays NaN.

Whole suite: 88 pass; ruff and strict mypy are clean.

## Not done or not verified

- No tuning and no probability calibration. Both would have to use only training months (an inner walk-forward) and be logged as trials.
- One model per path; no pooling across paths.
- Outage capacity (NP3-233) is still raw only and not a feature.
- Regime flag: every study day is after RTC+B, so there is nothing to flag.
- Diebold-Mariano tests and bootstrap intervals are Stage 5.
- The walk-forward was run twice on the test months: an unlogged dry run while developing, then the
  official, logged run (trial `6e010c9a66d0a8ea`). Between them only a feature name changed
  (`holiday` became `holiday_or_weekend`); configuration was identical and so were the scores.
