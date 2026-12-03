# ERCOT congestion and scarcity signals

Day-ahead forecasts of real-time congestion in the Texas power market (ERCOT), built only from public data, with the controls a trading desk would expect: no look-ahead, every forecast scored against the market, and each pass/fail rule written down before the result could be seen.

The project asks one practical question: **at 09:40 Central on the day before delivery, using only what had been published by then, can I forecast tomorrow's real-time congestion better than the market already does?**

> Personal research project, using public data and my own methods only. Not trading advice, and no trades were placed.

---

## Results at a glance

| Study | Question | Outcome |
|---|---|---|
| **Constraint binding (ERCOT)** | Will a transmission constraint bind in real time tomorrow? | **Pass.** Brier skill **+0.249** [95% CI +0.171, +0.331] against each constraint's own recent 7-day binding rate. PR-AUC 0.72 against 0.52. |
| **Constraint binding (PJM)** | Does the same design work on another market? | **Pass, on both the 2023–24 screen and a one-shot 2025 confirmation.** It works even though PJM's posting schedule allows no data from the day before. Results are not published here (see [Data and licensing](#data-and-licensing)). |
| **DART spread quantiles** (Stage 3) | Can fundamentals forecast the day-ahead/real-time spread distribution on five hub and zone paths? | **Mostly no.** It beat the naive "real time equals day ahead" forecast but lost to the market-implied distribution on 4 of 5 paths. |
| **Text signals** (Stages 4–5b) | Do ERCOT operations messages and notices, parsed by rules or embeddings, add skill? | **Not shown.** It passed the gate as originally written but failed the strict and redesigned gates. Final out-of-sample looks are pre-registered for Jan and Mar 2027. |
| **Event study** | Do outage or notice events move next-day spreads? | **No.** 0 of 48 combinations survived a Bonferroni correction. |
| **Weather uncertainty** (W0, W1) | Do NOAA GEFS ensemble mean and spread add skill over fundamentals? | **No.** It gained on only 1 of 4 paths in both screens. |

The negative results are kept on purpose. Most ideas didn't beat the market, and the write-ups say so.

---

## How the research is kept honest

**1. Point-in-time correctness.** Every feature is read through one gate, `AsOf(data_dir, decision_time)`, which returns only data whose *publication* time was before the decision. Publication times come from ERCOT's own posting metadata. For feeds without them (PJM), a conservative posting rule is written into the registration. Tests check that features built in the past can't see data published later ([`asof.py`](src/ercot_signal/asof.py), [`tests/test_asof.py`](tests/test_asof.py)).

**2. Benchmarked against the market, not a straw man.** Spread forecasts are scored against the market-implied distribution (`market_dist`) and "RT = DA". Constraint forecasts are scored against each constraint's own recent binding rate. A model counts as useful only if it beats those.

**3. Pre-registration.** Every study has a YAML registration in [`config/`](config/) that fixes the question, data window, features, model settings, metric and pass/fail gate *before* the outcome data is read. Its hash is stamped on the report. Changes are dated amendments that record whether they came before the data. Screens refuse to run twice, and the final test refuses a configuration or commit that no longer matches its registration.

**4. A lockbox.** Sep 1 – Nov 24, 2026 is held out and has never been opened. The code refuses to read it without a token, and it can be opened only once, through a pre-registered procedure, after a development check passes.

**5. A trial log.** Every scored run is appended to an append-only trial log with its configuration hash, so the number of attempts behind any result is visible.

**6. Honest uncertainty.** Skill comes with circular 7-day block-bootstrap confidence intervals, plus Diebold–Mariano tests and Bonferroni corrections where many tests are run.

---

## What's in the box

```
src/ercot_signal/
  client.py, catalog.py, pipeline.py   ERCOT public API client, report catalog, resumable archive
  normalise.py, dq.py, db.py           Raw files -> parquet (DuckDB); daily data-quality gate
  asof.py, timeutil.py                 Point-in-time reads; market-time and DST handling
  targets.py, benchmarks.py, metrics.py DART targets, market benchmarks, pinball/Brier/PR-AUC, bootstrap
  features.py, gridfeat.py, models.py  Fundamentals features; LightGBM, ridge and QRF models
  walkforward.py, ablation.py          Monthly expanding walk-forward with purge; ablations and placebos
  notices.py, rules.py, extract.py,    Operations messages and Market Notices: rules and LLM extraction,
  embed.py, textfeat.py, gold.py         embeddings, a gold set for measuring the extractor
  constraints.py                       Constraint-binding study (ERCOT)
  pjm.py, pjm_screen.py                PJM Data Miner 2 client (rate-limited, resumable) and replication
  gefs.py, w0.py, w1.py                NOAA GEFS ensemble weather features and screens
  lockbox.py, final.py, trials.py      Lockbox guard, pre-registered final test, trial log
  briefing.py                          Daily briefing written by a scheduled job
config/      Base config and one pre-registration per study
docs/        Stage-by-stage design notes and decisions
reports/     Generated reports (aggregates)
tests/       180+ tests, including point-in-time and leakage checks
deploy/      launchd (macOS) and cron examples for the hourly archive and daily jobs
```

**Stack:** Python 3.12, uv, DuckDB and Parquet, LightGBM, scikit-learn, pydantic, httpx, pytest, ruff, mypy.

---

## Running it

```bash
uv sync
cp .env.example .env            # add your own free ERCOT public API credentials; never commit .env
uv run pytest                   # the test suite needs no credentials or data
```

Collecting data and running a study:

```bash
uv run ercot-signal archive                   # capture ERCOT public reports (resumable)
uv run ercot-signal check --delivery 2026-11-25
uv run ercot-signal build-targets
uv run ercot-signal constraint-screen         # runs once, under config/side_constraints.yaml
uv run ercot-signal --help                    # every command
```

Data goes to `data/`, which is gitignored. Scheduling examples are in [`deploy/`](deploy/).

---

## Where to read more

- [`docs/stage0_discovery.md`](docs/stage0_discovery.md): data sources, publication timing and the decision-time choice
- [`docs/stage2_targets.md`](docs/stage2_targets.md) → [`docs/stage5b_rethink.md`](docs/stage5b_rethink.md): the main model, stage by stage
- [`docs/side_projects.md`](docs/side_projects.md): event study, weather, and constraint binding on ERCOT and PJM
- [`docs/next_steps.md`](docs/next_steps.md): the pre-registered final test and its two dated looks
- [`reports/side_constraints.md`](reports/side_constraints.md): the constraint-binding result in full

---

## Data and licensing

- **ERCOT:** public data from ERCOT's Public API and website. Raw data is not included in this repository.
- **NOAA GEFS:** public-domain weather forecasts.
- **PJM:** Data Miner 2 data is licensed for internal use, and redistributing it or results derived from it needs a PJM licence. So this repository contains the PJM code and pre-registration but **no PJM data, scores or reports**.
