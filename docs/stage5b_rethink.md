# Stage 5b: market-anchored rethink (development check)

Design, settings and gate G1' were committed (`9c47f07`) before any result; code at `c2c5377`.
Report: `reports/stage5b_dev.md` (trial `a4128678f48b996c`). Run: `uv run ercot-signal stage5b-dev`. The lockbox now opens only through the pre-registered final test (`docs/next_steps.md`).

## Design

Each quantile model starts from the market distribution and learns only a damped shift. The market distribution is climatology re-centred so its median is 0. "Damped" means fewer, smaller trees and stronger regularisation (`stage5b.lgbm`). The variants and placebo are the same as in Stage 5.

The test months are Feb–Apr 2026 (expanding training from Dec 5, monthly retraining, 2-day purge). These months had never been used to score a model.

**G1':** on at least 3 of 4 core paths, anchored plus_ab must (1) beat market_dist and (2) beat anchored fundamentals, each with a CI lower bound above 0, and (3) the placebo gain must vanish. The lockbox opens only if G1' passes here (`open_lockbox_only_if_dev_passes`).

## Result: G1' FAIL (market 0/4, text gain 0/4, placebo 4/4). The lockbox stays closed.

| core path | anchored fundamentals vs market | anchored plus_ab vs market | text gain (plus_ab vs fundamentals) |
|---|---|---|---|
| HB_WEST->HB_NORTH | +0.5% [-1.6, +2.5] | -1.2% [-3.4, +1.2] | -1.6% [-3.1, +0.1] |
| HB_SOUTH->HB_HOUSTON | +0.6% [-3.7, +3.8] | -0.8% [-4.8, +2.2] | -1.4% [-3.0, +0.2] |
| HB_PAN->HB_NORTH | **+2.0% [+0.2, +4.3]** | +1.6% [-0.1, +3.7] | -0.4% [-2.0, +1.2] |
| LZ_WEST->HB_WEST | +0.1% [-2.4, +3.1] | -0.4% [-2.8, +1.7] | -0.6% [-3.2, +1.4] |

What it shows:
- **The anchoring works.** Anchored models now track the market instead of losing to it by 10–55% as in Stage 3. Only HB_PAN's anchored fundamentals model beats it significantly.
- **Text adds nothing in Feb–Apr.** On every core path the gain is zero or slightly negative; part A (outages and messages) hurts HB_WEST->HB_NORTH (-2.0%, DM p=0.002).
- **The May–Aug text gains did not carry over.** The +7.7% on HB_SOUTH->HB_HOUSTON and +6.5% on HB_PAN->HB_NORTH were seen with the unanchored model. They don't reproduce here, so they probably came from a weak base model plus summer conditions, not a stable text signal.

Caveats:
- The development folds have short training histories. The February fold trains on about six weeks (Dec 19–Jan 28, because the anchor needs 14 days of history), and every fold includes the January storm.
- This window is a harder test than May–Aug, but it is the only clean one besides the lockbox.
- Text Part A uses the rule extractor, and its accuracy is unmeasured until the gold set is labelled.

## Tests

`tests/test_stage5b.py` (4 tests) covers:
- the lockbox: refuses uncommitted code, records the opening, allows an identical re-run, and refuses new code or new configuration after opening;
- lockbox folds need a token; development fold dates;
- feature builds refuse the lockbox without a token;
- the anchored model stays near the market with no signal, learns a real shift, and its quantiles never cross.

Whole suite: 112 pass; ruff and strict mypy are clean.
