# Side project 4 (scope): constraint binding on another market

Status: scoped 2026-11-30; PJM feasibility checked the same day from feed definitions only (no
constraint counts, prices or other outcome data seen). **Registered 2026-11-30:**
`config/side_pjm_constraints.yaml` (hash `056e859ebfc2a853` after amendment A1, made before any data). That file, not this scope, is binding where
they differ. Nothing downloaded yet.

## Question

The ERCOT constraint-binding screen passed: Brier skill of +25% [+17%, +33%] against each constraint's
recent 7-day rate. Does the same design beat the same baseline on a different grid? A pass on a
second market is much stronger evidence than one market. A fail limits the ERCOT result to ERCOT.

Every input is historical and outside ERCOT, so this never touches the lockbox or the final test's
window, and a result arrives in days instead of in June 2027.

## Market

| | PJM (preferred) | SPP (fallback) |
|---|---|---|
| RT binding constraints | `rt_marginal_value` in Data Miner 2: binding constraints and shadow prices by interval | `RTBM_BINDING_CONSTRAINTS` in the portal's file browser (5-minute) |
| DA binding constraints | `da_marginal_value` (unverified) | DA binding constraints dataset (unverified) |
| Forecasts as they stood | load forecast history feed (to verify) | to verify |
| Access | free account and API key: you create it, and it goes in `.env` | public files, no account |

PJM is preferred because its feeds are well documented and its history is long. If PJM has no
point-in-time load forecast history, or the key cannot be had for free, use SPP.

## Design: the ERCOT registration carried over, changing only what has to change

- **Universe:** the top 20 constraints by RT binding days in a selection year (2022; see the PJM section).
- **Target:** binds at least once in real time on delivery day D.
- **Decision time:** before the market's DA bid deadline on D-1 (PJM: 10:30 ET, so 09:30 ET).
- **Features:**
  - the same RT history set (D-1 so far, D-2, 7- and 30-day rates, days since bound, max 7-day shadow);
  - DA results for D-1;
  - system load forecasts for D, if they are available as they stood;
  - calendar and constraint code.
  - There's no RUC equivalent, so it's dropped.
- **Point in time:** these feeds have interval times but no publication times, so publication lags
  are registered conservatively in advance. For example, RT intervals of day X count as known only
  from noon on X+1 for "D-2 and older", and D-1 so far counts only intervals at least 2 hours before
  the decision.
- **Model:** one pooled LightGBM classifier with the ERCOT screen's settings and seed. No tuning.
- **Baselines:** the recent 7-day rate (the gate) and climatology. The DA result for D is a reference only.
- **Periods (proposed):**
  - selection year 2022;
  - screen with monthly walk-forward over 2023-2024;
  - confirmation 2025, untouched until the screen passes, opened once, trained once on everything
    before it, no retraining.
- **Gate:** the same as ERCOT, pooled Brier skill against the recent rate with a 95% block-bootstrap
  CI lower bound > 0 (7-day blocks, 2,000 draws, seed 11).

## Steps

1. **Feasibility, outcome-blind:** read only feed lists, column names and date coverage. No binding
   counts, no prices. Confirm that point-in-time load forecasts exist and fix the publication lags.
2. **Register:** write `config/side_xmarket.yaml` and commit it before any outcome data is fetched.
3. **Fetch:** the selection year and the screen years only (the 2025 confirmation stays unfetched
   until the screen passes).
4. **Screen**, report, add to `docs/side_projects.md`, record in `data/side_trials.jsonl`.
5. **Confirm** on 2025 only if the screen passes.

## Cost and dependencies

- Free. PJM needs a free account, which you would create yourself; I never handle the key except
  by reading it from `.env`.
- Uses the existing `httpx`, DuckDB and LightGBM; no new heavy dependency is planned.
- Data: binding-constraint history is small (likely tens of MB per year).

## PJM feasibility (2026-11-30, from Data Miner 2 feed definitions only)

| Feed | History | Posted | Point in time? |
|---|---|---|---|
| Real-Time Marginal Value (`rt_marginal_value`): monitored facility, contingency, shadow price | from 2010; 5-minute from Apr 1, 2018 | business days, 11:00-12:00 ET, for the previous day(s) | yes, by registered posting rule |
| Day-Ahead Marginal Value (`da_marginal_value`) | from 2010 | daily, 12:00-14:00 ET | yes: DA for D-1 is posted on D-2 |
| Historical Load Forecasts (`load_frcstd_hist`): RTO and three regions | from 2011 | snapshots every 6 hours, with "Evaluated At" time | yes: use forecasts evaluated before the decision |
| Hourly wind and solar forecasts | 30 days only | | no: dropped |

**What changes from the ERCOT design:**
- **No "D-1 so far":** PJM posts real-time constraints once per business day, not continuously. At a
  09:30 ET decision on D-1, the newest known RT day is D-3, and older after weekends and holidays.
  Registered rule: RT day X counts as known from 12:00 ET on the next PJM business day (weekdays
  except NERC holidays). The history features shift back accordingly (latest known day, 7- and
  30-day rates over known days, days since last known binding).
- **This makes the test harder:** the ERCOT model's strongest information was D-1 morning, which PJM
  doesn't provide. A PJM pass would show the idea travels; a PJM fail could come from the schedule
  rather than the idea, and the report must say so.
- **System inputs:** load forecasts for the RTO and the Mid-Atlantic, Southern and Western regions
  (day mean and max, latest snapshot before the decision). No wind or solar forecasts.
- **Constraint identity:** the monitored facility, all contingencies together. Names can change over
  the years; renamed facilities are not merged.
- **Periods (revised, using the most recent full years):** selection 2022, screen 2023-2024 (monthly
  walk-forward), confirmation 2025, which stays unfetched until the screen passes.

**Access and terms:**
- The API needs a free PJM account. Non-members are limited to 6 connections a minute, which is
  enough: a few hundred calls in total, run slowly.
- PJM's terms: data from Data Miner 2 is for internal use, and redistributing the data or anything
  derived from it requires a PJM redistribution licence. So the raw data and per-constraint tables
  stay in this private repository. Before putting PJM results anywhere public (a portfolio, a
  resume link), read PJM's terms yourself; summary statistics are probably fine, but I'm not a lawyer.

**Verdict:** feasible, at no cost, with the schedule change above.
