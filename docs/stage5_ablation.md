# Stage 5: text ablation and gate G1

Full report: `reports/stage5_ablation.md` (trial `830b8a81fc8b563c`). Run: `uv run ercot-signal ablation` (~6 minutes).

## Set-up

Same folds (May–Aug 2026), hyperparameters, seeds and training rows as Stage 3; only the columns differ.

| Variant | Columns |
|---|---|
| fundamentals | the 40 Stage 3 features |
| plus_a | + outage features and rule-based message features |
| plus_b | + 8 embedding components (PCA fitted on each fold's training items only) |
| plus_ab | both (the variant the gate judges, fixed in advance) |
| placebo_ab | plus_ab, but every day (train and test) carries the text of a random day 3–33 days earlier |

The placebo takes text from the past only, so it can never see the future. Any gain it keeps would come from seasonality or slow-moving state.

Statistics:
- 95% circular day-block bootstrap (7-day blocks, 2,000 draws), paired across models;
- Diebold-Mariano on daily loss with Newey-West lag 7;
- grouped permutation importance, where a group takes another test day's values for the same hour;
- the 10 worst large-move path-days, with the messages visible before each decision.

**Sanity check:** the fundamentals variant reproduces the Stage 3 LightGBM pinball scores exactly on every path.

**G1 was written into config and committed (`9a4f7d5`) before this run.** "Most core paths" means at least 3 of 4.
- **Spec version:** plus_ab beats RT=DA (CI lower bound > 0), and the placebo's gain over fundamentals has a CI lower bound of 0 or less.
- **Strict version:** additionally, plus_ab beats market_dist and the text gain over fundamentals is significant.

## Results

| core path | plus_ab vs fundamentals | placebo vs fundamentals | plus_ab vs market_dist |
|---|---|---|---|
| HB_SOUTH->HB_HOUSTON | **+7.7% [+4.3, +11.5]**, DM p<0.001 | +0.7% [-2.8, +4.3] | -13.9% [-23.7, -4.7] |
| HB_PAN->HB_NORTH | **+6.5% [+3.1, +9.9]**, DM p<0.001 | +1.3% [-0.3, +2.6] | -9.8% [-17.6, -3.4] |
| HB_WEST->HB_NORTH | -0.1% [-2.5, +2.1] | +0.9% [-0.3, +2.0] | -14.8% [-24.4, -6.2] |
| LZ_WEST->HB_WEST | +0.4% [-1.3, +2.0] | -0.2% [-1.5, +1.2] | **+6.0% [+2.1, +9.8]** |
| ELMCRK_RN->HB_NORTH (not core) | +2.9% [-7.7, +10.3] | -1.8% | -50.9% |

**G1 as written in the spec: PASS. G1 strict: FAIL.**
- **Spec version:** every core path beats RT=DA, and the placebo gain vanishes on all four. But fundamentals alone already beats RT=DA, so this half of the gate carries no information about text.
- **Strict version:** text adds significant skill on 2 of 4 core paths (3 needed), and only LZ_WEST->HB_WEST beats market_dist (3 needed).

What the evidence says:
- **Text helps two paths.** On HB_SOUTH->HB_HOUSTON and HB_PAN->HB_NORTH the gain is real by every check: it shows in all four months, and in HE13–24 most. It is significant on DM, and it disappears under the placebo, so it comes from the day's text, not from seasonality.
  - Most of it comes from part A: outages plus messages, +5.3–5.4%. The embeddings alone add +2.8–3.4%.
  - Grouped permutation importance assigns little to the text groups (largest: outages on HB_SOUTH, +0.022 pinball). The placebo is the stronger test of where the gain comes from. Even so, the size of any single text feature's contribution is uncertain.
- **Text does not help HB_WEST->HB_NORTH (the MVP path) or LZ_WEST->HB_WEST.**
- **The gain is not enough to beat the market's median.** Text closes about a third of the gap to market_dist on the two paths it helps, but the augmented model still loses to it on 3 of 4 core paths.
- **Tail and scarcity models improve with text but stay poor.** Text raises PR-AUC for several tail and scarcity targets, but Brier skill is still mostly negative against climatology or the training rate, because of the overconfidence seen in Stage 3. HB_WEST RT > p95 is the exception: Brier skill +5.5%, PR-AUC 0.192 vs 0.074.
- **The worst errors carried no warning in the text.** The worst large-move days are mostly late-summer West events (Jul 22, Aug 24–26). Before those decisions, the messages were routine or absent.

## Tests

`tests/test_stage5.py` (6 tests) covers:
- the bootstrap: zero skill for identical models, an exact CI for a uniform improvement, and paired, seeded resampling;
- Diebold-Mariano: correct sign and significance, and NaN (never "significant") for constant differences;
- the placebo uses only days 3–33 earlier;
- feature groups;
- the G1 logic in three cases (both versions pass; spec passes but strict fails; the placebo keeps the gain).

Whole suite: 108 pass; ruff and strict mypy are clean.

## Limits

- **Reused test months.** May–Aug have now been evaluated in Stages 3 and 5. The lockbox (Sep 1–Nov 24) is still untouched and is the only clean out-of-sample check left.
- **Rules, not an LLM.** Text Part A used the rule extractor. The gold set is still unlabelled, so extraction accuracy is unmeasured.
- **No tuning or calibration, for any variant.** The tail and scarcity numbers inherit the overconfidence seen in Stage 3.
- **The placebo can keep some legitimate signal.** Text from 3–33 days earlier can still matter, for example long outages, so a small placebo gain would not by itself mean leakage.
