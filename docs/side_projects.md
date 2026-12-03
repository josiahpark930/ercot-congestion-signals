# Side projects while the final test waits

The rules apply to every side project:
- It never uses the lockbox (Sep 1 – Nov 24, 2026) or the final test's development window (Dec 4, 2026 – Feb 28, 2027). `events.check_window` refuses both.
- Its code stays outside the final test's stamp: `final.py` doesn't import it.
- It has its own trial log at `data/side_trials.jsonl`.
- Its gates are written down before its results.

## 1. Event study (screen run 2026-11-28)

- **Registration:** `config/side_events.yaml`, hash `4c74c5678da80fc9`, written before the run.
- **Report:** `reports/side_event_study.md`.
- **Run:** `uv run ercot-signal event-screen`.

**Question:** on days after a grid event is published (before the 09:40 decision), does a path's DART behave differently from other days of the same month?
- **Events:**
  - a top-decile volume of new outage MW in the path's zones;
  - a GTC or constraint-management notice in the path's zones in the last 14 days;
  - a constraint in the path's zones in the latest hourly RUC study;
  - a new Watch, Advisory, Alert, EEA or OCN message.
- **Outcomes:**
  - mean DART, where a shift would mean the day-ahead market under-reacts;
  - whether any hour moved by $20 or more, where a difference would mean risk is predictable;
  - the market benchmark's pinball loss.
- **Screen:** Dec 7, 2025 – Aug 31, 2026, with 48 tests, Bonferroni-corrected, and a month-stratified effect with a 7-day block bootstrap.

**Result: 0 of 48 pass.**
- **Nominal 95% hits:** three tests clear the uncorrected 95% interval. About 2.4 would be expected by chance, so these are noise.
  - new outages in the Houston zones, with mean DART on `HB_SOUTH->HB_HOUSTON` about $1.80 lower;
  - two lower market losses on `LZ_WEST->HB_WEST`.
- **RUC event, design flaw:** the RUC event flags 98–117 of 122 days on three paths. Almost every day has some constraint in those zones, so there is little left to compare against. That's a flaw in this registered event; a count or MW threshold would have been better. It can't be changed after the result. Any revised version has to be registered fresh and judged on new data only.
- **Overall:** this agrees with the main project. Public grid events, as defined here, carry no detectable day-ahead information that the market misses, neither in direction nor in risk.

**Confirmation:** none is scheduled, since nothing passed. The registration's confirm window (Mar–May 2027) stays unused.

## 2. Weather and forecast uncertainty (scoped 2026-11-28; W0 screened the same day)

**Idea:** DART comes mostly from forecast error (wind, solar, load). The main project gave the model ERCOT's central forecasts only. This project asks whether **how uncertain** tomorrow's forecasts are predicts how widely DART spreads. A width signal could help the quantile model even if the market prices the centre.

### What was checked
- **ERCOT's own uncertainty is already archived.** Wind (`wind_region`) has STWPF (central), WGRPP and actual generation (GEN) by region. Solar (`solar_region`) has STPPF, PVGRPP and GEN. WGRPP is ERCOT's 80%-exceedance (P80) forecast, a deliberately low estimate. No model has used WGRPP, PVGRPP or recent forecast errors so far.
- **Open-Meteo is unsuitable.** It doesn't appear to keep past ensemble runs, and a maintainer said ensembles aren't archived. Its past-run archives are mostly single models.
- **NOAA GEFS on AWS** (`noaa-gefs-pds`, free, no account) keeps every run.
  - It includes ready-made ensemble **mean (`geavg`) and spread (`gespr`)** files at 0.5°.
  - Each GRIB file has an `.idx` index, so single fields can be downloaded by byte range.
  - The 06z run's files were posted around 09:47 UTC (03:47 CPT), comfortably before the 09:40 CPT decision. The S3 posting time gives a point-in-time timestamp.
- **Measured field sizes**, per lead time and per file:
  - 2 m temperature: about 94 KB;
  - 10 m wind U and V: about 207 KB each;
  - total cloud: about 142 KB;
  - solar radiation (DSWRF): about 53 KB.

  That's about 0.7–0.9 MB per lead time. Delivery day D covers leads +24 h to +48 h of the 06z run on D-1, which is 9 three-hourly steps.
- **Hub-height (80 m or 100 m) wind** exists only in the 31 member files, not in mean or spread. One field is about 270 KB per member and step.
- **Disk:** 28 GB free, and the data folder is 2.3 GB. Downloads would be cut to Texas in memory, so only a few MB per day are kept.
- **Libraries:** decoding GRIB needs `eccodes` (a 0.1 MB Python wrapper) plus `eccodeslib` (a 9 MB macOS arm64 binary, which pulls in `eckitlib`). That's roughly 20–30 MB in all. `xarray` and `cfgrib` aren't needed. The alternative, `pygrib`, is a 20 MB wheel plus `pyproj`.

### Plan, in order

| Step | What | Data / cost | Needs |
|---|---|---|---|
| W0 | ERCOT's own uncertainty: STWPF − WGRPP and STPPF − PVGRPP by region for D; recent forecast errors (GEN vs the forecast published before) over the last 7 days | already archived, free | nothing |
| W1 | GEFS 06z mean and spread over Texas zones, D-1 run, leads 24–48 h: 10 m wind, 2 m temperature, cloud, solar radiation; plus disagreement between the GEFS mean and ERCOT's forecast | ~15 MB download per day, ~4 GB for Dec 2025 – Aug 2026; free | your OK for `eccodes` + `eccodeslib` |
| W2 | optional, only if W1 shows promise: 100 m wind from all 31 members, giving probabilistic wind power by region | ~150 MB per day, ~40 GB download (kept: Texas only); free but hours of downloading | W1 |

### How it would be judged (to be registered before any result)
- **Model:** the anchored model from the final test, with fundamentals plus each W feature group, against anchored fundamentals alone. That is the same comparison as the text layer, so the answers line up.
- **Screen:** walk-forward months inside Dec 2025 – Aug 2026 only, with pinball skill, block-bootstrap intervals, and a placebo using weather from a random other day.
- **Confirmation:** once, on Mar–May 2027, run from Jun 2, 2027, with the gate fixed in advance.
- **Off limits:** the lockbox and Dec 4, 2026 – Feb 28, 2027 are refused, and weather for those days isn't downloaded.
- **Code:** stays outside the final test's stamp. The anchored model is reused through imports only, not edited.

### W0 result (screen run 2026-11-28)

- **Registration:** `config/side_weather_w0.yaml`, hash `999365fde93f47bb`, written before the run.
- **Report:** `reports/side_w0.md`.
- **Run:** `uv run ercot-signal w0-screen`, which takes about 75 seconds.

**W0 fails the screen:** it beats anchored fundamentals on 1 of 4 core paths, against 3 needed. The placebo gain vanishes on all 4.

| path | W0 skill vs fundamentals (95% CI) |
|---|---|
| `HB_PAN->HB_NORTH` | **+2.7% [+0.7%, +4.9%]**; placebo −0.6%, so the gain is real |
| `HB_SOUTH->HB_HOUSTON` | +1.4% [−0.2%, +2.7%] |
| `HB_WEST->HB_NORTH` | −0.1% |
| `LZ_WEST->HB_WEST` | −1.3% [−2.7%, −0.1%], worse |

- **The Panhandle result is plausible:** that path is the most wind-driven. But it is one path chosen after looking, so it can't be promoted. A Panhandle-only hypothesis would have to be registered fresh and judged on new data only (for example, Mar–May 2027).
- **Even with W0, the anchored models still lose to the market benchmark** on 4 of 5 paths (May–Aug 2026), as before.
- **Caveat:** ERCOT's actual generation includes curtailment, so the "recent error" features mix forecast misses with output that was cut back.
- **No confirmation run is scheduled.**
- **Cleanup:** the derived files, about 7 MB, can be removed with `uv run ercot-signal side-clean w0 --yes`. The registration, report and trial-log entry stay as the record.

### W1 setup (2026-11-28)

- **Registration:** `config/side_weather_w1.yaml`, written before any screen-window data was downloaded.
- **Commands:**
  - `uv run ercot-signal w1-fetch` downloads and is resumable.
  - `uv run ercot-signal w1-screen` runs the screen.
  - `uv run ercot-signal side-clean w1 [--yes]` lists, or with `--yes` deletes, the stored days and derived files.
- **Data:** NOAA GEFS ensemble mean (`geavg`) and spread (`gespr`) from D-1's 06z run, or 00z if 06z wasn't posted before the decision. The posting time is the S3 `Last-Modified` of the run's index files.
  - Each field is downloaded by byte range and cut to a Texas box in memory. About 107 KB per day is stored in `data/weather/gefs/`, so the whole window is about 30 MB.
  - Sample posting times were around 10:07 UTC (04:07 CST), well before the 09:40 decision.
- **Library:** `eccodes` + `eccodeslib`, about 73 MB unpacked, approved 2026-11-28.
- **Shared runner:** W0 and W1 are judged by the same code (`sidescreen.py`). Rerunning W0 through it reproduced its report exactly.

### W1 result (screen run 2026-11-28)

- **Report:** `reports/side_w1.md`.
- **Registration:** hash `fd0f34ff03996f68`.
- **Trial:** `c017c13d96d1d85c`.

**W1 fails the screen:** it beats anchored fundamentals on 1 of 4 core paths, against 3 needed. The placebo gain vanishes on all 4.

| path | W1 skill vs fundamentals (95% CI) | placebo |
|---|---|---|
| `HB_SOUTH->HB_HOUSTON` | **+2.3% [+0.5%, +4.0%]** | −0.4% |
| `HB_PAN->HB_NORTH` | +2.2% [−0.5%, +4.8%] | +0.6% |
| `HB_WEST->HB_NORTH` | +1.9% [−1.3%, +5.5%] | −0.1% |
| `LZ_WEST->HB_WEST` | +0.1% | +0.5% |
| `ELMCRK_RN->HB_NORTH` (not a core path) | +3.5% [+0.3%, +7.1%] | +1.4% |

- **Positive everywhere, but small:** the point estimate is positive on every path, while only Houston clears its interval. Weather seems to add a little everywhere, too little to show up on 123 days per path.
- **Still behind the market:** even with W1, the anchored model loses to the market benchmark on 4 of 5 paths.
- **W2 (hub-height wind) is not started:** its registered condition was "only if W1 shows promise", and W1 failed the screen.
- **No confirmation run is scheduled.** A combined weather layer (W0 + W1) tested only on new data would be a new hypothesis. It would need its own registration before Mar 1, 2027, and couldn't count these screen results as evidence.
- **Cleanup:** `uv run ercot-signal side-clean w1 --yes` removes the 31 MB of stored GEFS days and the derived files. Any later confirmation would need them again (about an 8-minute download).

## 2b. Pooled weather confirmation (registered 2026-11-28, runs from 2027-06-02)

- **Registration:** `config/side_weather_confirm.yaml`.
- **Run:** `uv run ercot-signal weather-confirm`.
- **The test:** a new hypothesis that W0 and W1 together give a small gain across paths. The model is trained once on Dec 7, 2025 – Aug 31, 2026 and tested once on Mar 1 – May 31, 2027.
- **The gate:** pooled pinball skill over the 4 core paths beats anchored fundamentals (CI lower bound > 0), and the placebo's pooled skill doesn't (CI lower bound ≤ 0).
- **When it can run:** it refuses before Jun 2, 2027, and until the final test has concluded, because March's price lags reach into the final test's window. The lockbox is always refused.
- **Power caveat, stated in advance:** a ~2% effect may come out inconclusive.

## 3. Constraint binding (screen run 2026-11-28)

- **Registration:** `config/side_constraints.yaml`, hash `6017fe1de1c3c58a`.
- **Report:** `reports/side_constraints.md`.
- **Run:** `uv run ercot-signal constraint-screen`, about 3 minutes.

**Question:** at 09:40 on D-1, can we forecast which of the 20 most frequently binding constraints will bind in real time on D, better than each constraint's own recent rate?

**Result: PASS.**
- **Against the registered baseline:** pooled Brier skill vs the 7-day rate is **+25% [+17%, +33%]**. PR-AUC is 0.72 vs 0.52, and the base rate is 34.5%.
- **Breadth:** it beats the recent rate on 18 of 20 constraints, and beats climatology by +27%.
- **Post-hoc sanity check:** it also beats a simple persistence logistic ("bound on D-1 morning" plus the 7-day rate) by +17% [+11%, +22%]. That check was chosen after seeing the screen.

**What it is and isn't:**
- **It is** a physical risk forecast: which grid limits will bind tomorrow.
- **It is not** a market edge. Nothing here is compared with prices, and the DAM reference is a weak (name-matched, 0/1) comparison.
- **Turning it into a price test:** feed the predicted probabilities into the DART model. That would need its own registration and a test on new data.

**Confirmation (code written 2026-11-28):** `uv run ercot-signal constraint-confirm`.
- **When:** it refuses before Jun 2, 2027, and until the final test has concluded, because its 30-day histories reach into February.
- **Amendment:** the training rule was missing from the registration. I added it on 2026-11-28, after the screen but before any confirmation data exists, choosing the least flexible option.
- **Model:** one model, trained once on the screen's rows (Dec 7, 2025 – Aug 30, 2026), with the same 20 constraints, features and settings. It is tested with no retraining on Mar 1 – May 31, 2027.
- **Outcomes and gate:** outcomes count as published when the run starts. The gate is the same as the screen's.
- **Output:** `reports/side_constraints_confirm.md`.

**Live use (added 2026-11-30):** the daily briefing shows tomorrow's binding probability for each of the 20 constraints from the same frozen confirmation model, next to the recent 7-day rate (`constraints.live`).
- **Not scored:** nothing compares these forecasts with outcomes before the June 2027 confirmation, and the model is never retrained, so showing them doesn't weaken it.
- **Lockbox:** its publications are hidden from the inputs. Until about late December, the 7- and 30-day histories rest on the few days since Nov 25, so the forecasts are weaker than in the screen.
- **Cost:** the first run builds the training rows (about 3 minutes, `derived/side_constraints_confirm_train.jsonl`); later runs take seconds.

## 4. Constraint binding on PJM (registered 2026-11-30)

- **Registration:** `config/side_pjm_constraints.yaml`, hash `056e859ebfc2a853` after amendment A1 (first version `a50350c8d2dffb00`). Scope and feasibility: `docs/side_cross_market.md`.
- **Amendment A1 (2026-11-30, before any PJM data was fetched):** PJM's API guide showed the historical load feed uses different area names (RTO, MIDATL, DOM and western zones), so the load areas were remapped, with WEST as the sum of six western zones. It also fixed details the registration left open: folds train only on outcomes posted by their first decision, days with no RT rows are gaps, rates need 3 known days, and the screen runs once.
- **Question:** does the ERCOT constraint-binding design beat each constraint's recent 7-day rate on PJM?
- **Main difference:** PJM posts real-time constraints once per business day, so the newest known day at a 09:30 EPT decision is D-3 (older after weekends). There is no D-1 information.
- **Periods:** 2022 picks the 20 constraints; the screen walks forward monthly over 2023-2024; 2025 is the confirmation, fetched only if the screen passes.
- **Terms:** PJM data is for internal use; raw data and per-constraint tables stay in this private repository.
- **Status (public copy):** the screen (2023-2024) and the one-shot 2025 confirmation have both been run under this registration. PJM Data Miner 2 data is licensed for internal use, and publishing results derived from it needs a PJM redistribution licence, so the scores, reports and data are kept out of this public repository. The code, the registration and its amendment are here in full.
- **Correction to A1 (found after the fetch, no change made):** A1 says DEOK and EKPC are absent from the load feed, but they are present. WEST stays the registered sum of six zones (AEP, APS, ATSI, COMED, DAY, DUQ). Changing it after the data arrived would be a post-hoc choice.
- **To fetch:** put a free PJM API key in `.env` as `PJM_API_KEY`, then run `uv run ercot-signal pjm-check` (reads field names only, must pass) and `uv run ercot-signal pjm-fetch` (about 1-2 hours at the non-member rate limit; resumable), then `uv run ercot-signal pjm-screen` (once). The fetch refuses anything after 2024 until the screen has passed. Reports are written to `reports/side_pjm*.md` (aggregates only) and are not published here.
