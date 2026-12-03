# Paused for data collection (decided 2026-11-28)

The project is collecting data before any further model test.

## Where things stand
- **G1 strict failed** (Stage 5).
- **G1' failed on the Feb–Apr development check** (Stage 5b). The anchored model now tracks the market, but text added nothing there.
- **The lockbox (Sep 1–Nov 24, 2026) has never been opened.** `data/lockbox_opened.json` does not exist.
- **New inputs exist but haven't been tested:** Market Notices, the hourly RUC (from May 1, 2026) and the weekly RUC (from Oct 30, 2026).

## What runs meanwhile
- **The launchd jobs on this Mac** archive every hour and run the daily data-quality gate. That covers ERCOT prices, forecasts and constraints, Operations Messages, Market Notices, and RUC constraint studies.
- **Check them:** `launchctl list | grep ercotsignal`, and the log at `data/logs/launchd.log`.

## Final test: pre-registered 2026-11-28, amended the same day to two looks (`final_test` in `config/base.yaml`)

The design and procedure were fixed before any data after Nov 27, 2026 existed. The amendment to two looks was made the same day, also before any such data. `load_config` refuses a registration whose development check would touch the lockbox, or whose looks are out of order.

| | |
|---|---|
| Model | market-anchored LightGBM (`stage5b.lgbm`), variants fundamentals / plus_a / plus_b / plus_ab plus the placebo; plus_ab is judged |
| Part A | outages, rule-extracted Operations Messages, Market Notices, hourly and weekly RUC constraints |
| Part B | message embeddings (PCA fitted on training items only) |
| Development check | one model per variant, trained once on Dec 5, 2025 – Aug 31, 2026, tested from Dec 4, 2026 with no retraining; no lockbox day used anywhere (training rows, price lags, benchmark or percentile history) |
| Gate | G1' on 3 of 4 core paths: beat market_dist, beat anchored fundamentals, placebo gain vanishes |
| Lockbox | opened once, only if a development look passes; expanding monthly walk-forward on Sep, Oct and Nov 2026; G1' there (95%) is the final verdict |

| Look | Earliest run | Test days | "Beats" conditions use | Placebo condition uses |
|---|---|---|---|---|
| interim | Jan 17, 2027 | Dec 4 – Jan 15 (43 days) | 99% intervals | 95% intervals |
| final | Mar 2, 2027 | Dec 4 – Feb 28 (87 days) | 95% intervals | 95% intervals |

**Why two looks with a stricter interim:**
- Looking twice gives noise two chances to pass. The stricter 99% interim gate keeps the chance of a false pass near the single-look level: roughly 3% instead of 2.5% per condition.
- The placebo condition stays at 95% at both looks. A wider interval would make "the placebo gain vanishes" easier to meet, so it never gets one.

**Rules between looks:**
- **Interim passes:** the final look is refused, and the lockbox may be opened.
- **Interim fails:** nothing changes. The final look must run with the same commit and configuration as the interim.
- **Order:** the interim look can't run after the final one.

### How it runs (code in `src/ercot_signal/final.py`)

Step 1, one look at a time, on a clean commit, from that look's date:

```bash
uv run ercot-signal final-dev --look interim
```
```bash
uv run ercot-signal final-dev --look final
```

Each look:
- refuses before its date, on a dirty tree, out of order, or if the config no longer matches the registration (variants, the judged plus_ab, the rule extractor, the Part A/B inputs);
- rebuilds the hourly price table and refuses until every hour of its last test day is complete on every path;
- builds features for Dec 7, 2025 – Aug 31, 2026 and Dec 4, 2026 through its last test day into `derived/final_*_<look>.jsonl`. Text features also cover Nov 25 – Dec 3, but only as placebo donors, never as test days;
- runs one anchored model per variant on that look's fold. Training is identical at both looks, and training targets must have been public before the lockbox began (Sep 1, 00:00 Central);
- applies G1' and writes `reports/final_<look>.md` and `derived/final_<look>_scores.json`, stamped with the commit and config hash. A re-run with other code or config is refused.

Step 2, only if a look passed:

```bash
uv run ercot-signal final-lockbox --yes-open-the-lockbox
```

It needs the same commit and config as every look that ran. It opens the lockbox once and writes `reports/final_lockbox.md`. The old Stage 5b `open-lockbox` command is gone, so this is the only way in.

**How lockbox days stay out of step 1:**
- **Prices:** every price read goes through the `hourly` view with lockbox delivery days removed. That covers targets, price lags, benchmark and climatology history, the market anchor and scarcity-percentile history.
- **Publications:** `AsOf` hides everything published during the lockbox, Sep 1 00:00 to Nov 25 00:00 Central.

**Known effects of the exclusion, all expected:**
- Notices from Nov 19–24 are hidden from the 14-day counts of the first test days.
- Outages open through November look "first seen" on Nov 25. That inflates the "new outage" counts on the placebo-donor days only, and has decayed away by Dec 4.
- The scarcity percentile label (90-day window, 30 observations needed) is undefined until early January, so those hours drop out of the scarcity scores.

## What the stamp covers

Each look and the lockbox step record a stamp, and later steps must match it. The stamp has three parts:
- **Modelling code:** a hash of `final.py`, every package module it imports, and `config/paths.yaml`.
- **Modelling config:** a hash of the config sections in `lockbox.MODEL_CONFIG`.
- **Commit:** recorded for reference only, not compared.

The archiver, parsers, data-quality gate, CLI and briefing are outside the stamp. They can be fixed between looks without blocking the final look, and every change stays in git history. A test fails if a new config section is added without being classed as modelling or collection.

## Daily briefing (not a forecast)

`uv run ercot-signal briefing [--delivery YYYY-MM-DD]` writes `reports/briefings/<delivery>.md`, which is not committed. The daily launchd job (10:41 ET) also writes tomorrow's briefing after the archive and gate. A briefing failure sends an alert but doesn't fail the job.

It is built as of the decision time, through `AsOf` and the price view, with lockbox days and publications excluded. It shows:
- **Market ranges** per path: the benchmark DART distribution for the same hour and month, re-centred on RT = DA, plus the typical uncentred DART.
- **Scarcity base rates** per hub.
- **The last 24 hours of publications:** Operations Messages with their rule extraction, Market Notices, constraints from the latest hourly and weekly RUC studies, and new outages. Each is tagged with the paths whose zones it touches.

It contains no model output until a look passes.

Market ranges and scarcity rates say "not enough history" until 14 days of non-lockbox history exist. November 2026 lacks them, since nearly all of it is in the lockbox. From Dec 1 the same-month history is Dec 2025.

## Waiting on you
- **Gold set:** labels for `reports/gold_set_to_label.csv`, which measure the rule extractor.
- **Optional VPS:** removes the gaps while the Mac sleeps.
