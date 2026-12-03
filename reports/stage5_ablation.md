# Stage 5: text ablation and gate G1

Folds, hyperparameters and seeds as Stage 3 (test 2026-05, 2026-06, 2026-07, 2026-08). Extractor: `rules`. CIs: 95% circular day-block bootstrap, 7-day blocks, 2000 draws. DM: Diebold-Mariano on daily loss, Newey-West lag 7. Gate fixed in config before this run. Trial `830b8a81fc8b563c`.

## Gate G1

Augmented variant: `plus_ab`. Need at least 3 of 4 core paths.

| core path | beats RT=DA | beats market_dist | text gain over fundamentals | placebo gain vanishes |
|---|---|---|---|---|
| `HB_WEST->HB_NORTH` | yes | no | no | yes |
| `HB_SOUTH->HB_HOUSTON` | yes | no | yes | yes |
| `HB_PAN->HB_NORTH` | yes | no | yes | yes |
| `LZ_WEST->HB_WEST` | yes | yes | no | yes |

**G1 as written in the spec: PASS.** **G1 strict: FAIL.**

## Pinball skill (point and CI)

### `ELMCRK_RN->HB_NORTH` (123 days, 2950 hours, 41 large-move days)

| variant | pinball | vs fundamentals | DM p | vs market_dist | vs RT=DA | 90% cov | large-move-day pinball |
|---|---|---|---|---|---|---|---|
| fundamentals | 2.555 | - | - | -0.554 [-0.859, -0.324] | -0.178 [-0.428, +0.001] | 0.93 | 3.469 |
| plus_a | 2.518 | +0.014 [-0.082, +0.085] | 0.743 | -0.531 [-0.902, -0.274] | -0.161 [-0.461, +0.038] | 0.94 | 3.323 |
| plus_b | 2.412 | +0.056 [+0.003, +0.108] | 0.061 | -0.467 [-0.739, -0.257] | -0.113 [-0.334, +0.044] | 0.93 | 3.335 |
| plus_ab | 2.481 | +0.029 [-0.077, +0.103] | 0.537 | -0.509 [-0.868, -0.263] | -0.144 [-0.430, +0.042] | 0.94 | 3.283 |
| placebo_ab | 2.601 | -0.018 [-0.045, +0.005] | 0.128 | -0.582 [-0.885, -0.349] | -0.200 [-0.455, -0.014] | 0.95 | 3.504 |
| market_dist | 1.644 | | | | | 0.85 | |

plus_ab skill vs fundamentals by month: 2026-05 +0.141, 2026-06 +0.018, 2026-07 -0.046, 2026-08 -0.007; by hours: HE1-6 -0.007, HE13-18 +0.032, HE19-24 +0.053, HE7-12 -0.001

### `HB_PAN->HB_NORTH` (123 days, 2950 hours, 25 large-move days)

| variant | pinball | vs fundamentals | DM p | vs market_dist | vs RT=DA | 90% cov | large-move-day pinball |
|---|---|---|---|---|---|---|---|
| fundamentals | 1.572 | - | - | -0.174 [-0.287, -0.084] | +0.134 [+0.042, +0.206] | 0.91 | 2.463 |
| plus_a | 1.489 | +0.053 [+0.021, +0.084] | 0.001 | -0.112 [-0.203, -0.042] | +0.180 [+0.099, +0.241] | 0.91 | 2.442 |
| plus_b | 1.518 | +0.034 [+0.008, +0.065] | 0.025 | -0.134 [-0.226, -0.059] | +0.164 [+0.085, +0.222] | 0.91 | 2.454 |
| plus_ab | 1.470 | +0.065 [+0.031, +0.099] | 0.000 | -0.098 [-0.176, -0.034] | +0.191 [+0.123, +0.243] | 0.91 | 2.438 |
| placebo_ab | 1.552 | +0.013 [-0.003, +0.026] | 0.094 | -0.159 [-0.267, -0.073] | +0.145 [+0.054, +0.217] | 0.93 | 2.422 |
| market_dist | 1.339 | | | | | 0.88 | |

plus_ab skill vs fundamentals by month: 2026-05 +0.044, 2026-06 +0.074, 2026-07 +0.119, 2026-08 +0.030; by hours: HE1-6 +0.011, HE13-18 +0.110, HE19-24 +0.072, HE7-12 +0.017

### `HB_SOUTH->HB_HOUSTON` (123 days, 2950 hours, 29 large-move days)

| variant | pinball | vs fundamentals | DM p | vs market_dist | vs RT=DA | 90% cov | large-move-day pinball |
|---|---|---|---|---|---|---|---|
| fundamentals | 1.459 | - | - | -0.234 [-0.372, -0.124] | +0.138 [+0.043, +0.206] | 0.94 | 2.288 |
| plus_a | 1.381 | +0.054 [+0.026, +0.084] | 0.001 | -0.168 [-0.274, -0.072] | +0.184 [+0.114, +0.235] | 0.94 | 2.224 |
| plus_b | 1.419 | +0.028 [+0.014, +0.040] | 0.000 | -0.200 [-0.327, -0.093] | +0.162 [+0.070, +0.225] | 0.94 | 2.217 |
| plus_ab | 1.347 | +0.077 [+0.043, +0.115] | 0.000 | -0.139 [-0.237, -0.047] | +0.204 [+0.141, +0.250] | 0.94 | 2.179 |
| placebo_ab | 1.449 | +0.007 [-0.028, +0.043] | 0.717 | -0.226 [-0.347, -0.117] | +0.143 [+0.063, +0.204] | 0.94 | 2.288 |
| market_dist | 1.183 | | | | | 0.86 | |

plus_ab skill vs fundamentals by month: 2026-05 +0.115, 2026-06 +0.049, 2026-07 +0.083, 2026-08 +0.049; by hours: HE1-6 +0.013, HE13-18 +0.068, HE19-24 +0.117, HE7-12 +0.056

### `HB_WEST->HB_NORTH` (123 days, 2950 hours, 27 large-move days)

| variant | pinball | vs fundamentals | DM p | vs market_dist | vs RT=DA | 90% cov | large-move-day pinball |
|---|---|---|---|---|---|---|---|
| fundamentals | 1.575 | - | - | -0.147 [-0.248, -0.059] | +0.157 [+0.081, +0.216] | 0.90 | 2.741 |
| plus_a | 1.568 | +0.004 [-0.018, +0.025] | 0.717 | -0.142 [-0.247, -0.051] | +0.160 [+0.085, +0.218] | 0.88 | 2.820 |
| plus_b | 1.587 | -0.008 [-0.024, +0.008] | 0.369 | -0.156 [-0.249, -0.074] | +0.150 [+0.080, +0.204] | 0.88 | 2.763 |
| plus_ab | 1.577 | -0.001 [-0.025, +0.021] | 0.918 | -0.148 [-0.244, -0.062] | +0.156 [+0.087, +0.208] | 0.87 | 2.841 |
| placebo_ab | 1.561 | +0.009 [-0.003, +0.020] | 0.135 | -0.137 [-0.239, -0.048] | +0.164 [+0.086, +0.224] | 0.89 | 2.735 |
| market_dist | 1.373 | | | | | 0.87 | |

plus_ab skill vs fundamentals by month: 2026-05 +0.005, 2026-06 +0.009, 2026-07 -0.015, 2026-08 -0.013; by hours: HE1-6 -0.027, HE13-18 +0.012, HE19-24 -0.001, HE7-12 +0.001

### `LZ_WEST->HB_WEST` (123 days, 2950 hours, 16 large-move days)

| variant | pinball | vs fundamentals | DM p | vs market_dist | vs RT=DA | 90% cov | large-move-day pinball |
|---|---|---|---|---|---|---|---|
| fundamentals | 0.979 | - | - | +0.056 [+0.020, +0.094] | +0.303 [+0.277, +0.328] | 0.85 | 2.613 |
| plus_a | 0.975 | +0.004 [-0.016, +0.022] | 0.708 | +0.060 [+0.022, +0.098] | +0.306 [+0.278, +0.332] | 0.85 | 2.675 |
| plus_b | 0.986 | -0.007 [-0.020, +0.002] | 0.170 | +0.050 [+0.010, +0.088] | +0.299 [+0.270, +0.323] | 0.86 | 2.618 |
| plus_ab | 0.975 | +0.004 [-0.013, +0.020] | 0.671 | +0.060 [+0.021, +0.098] | +0.306 [+0.283, +0.329] | 0.85 | 2.678 |
| placebo_ab | 0.981 | -0.002 [-0.015, +0.012] | 0.725 | +0.054 [+0.021, +0.089] | +0.302 [+0.274, +0.328] | 0.87 | 2.690 |
| market_dist | 1.037 | | | | | 0.83 | |

plus_ab skill vs fundamentals by month: 2026-05 +0.018, 2026-06 +0.006, 2026-07 -0.041, 2026-08 +0.011; by hours: HE1-6 +0.014, HE13-18 -0.009, HE19-24 +0.007, HE7-12 -0.007

## Grouped permutation importance (augmented; pinball increase when a group takes another day's values)

| path | forecasts | market_lags | congestion | calendar | text_a_messages | text_a_outages | text_b_embeddings |
|---|---|---|---|---|---|---|---|
| `HB_WEST->HB_NORTH` | +0.029 | -0.010 | -0.002 | -0.002 | +0.010 | -0.001 | -0.005 |
| `HB_SOUTH->HB_HOUSTON` | +0.046 | +0.025 | +0.003 | -0.001 | +0.001 | +0.022 | -0.001 |
| `HB_PAN->HB_NORTH` | +0.098 | -0.002 | +0.000 | +0.003 | +0.006 | -0.005 | -0.001 |
| `LZ_WEST->HB_WEST` | +0.028 | +0.025 | +0.001 | -0.001 | +0.004 | +0.013 | -0.008 |
| `ELMCRK_RN->HB_NORTH` | +0.023 | +0.008 | +0.001 | +0.000 | +0.004 | +0.029 | +0.004 |

## Tail models (Brier skill vs training rate / PR-AUC)

| path | side | events | fundamentals | plus_a | plus_b | plus_ab | placebo_ab |
|---|---|---|---|---|---|---|---|
| `ELMCRK_RN->HB_NORTH` | p_up | 48 | -0.023 / 0.075 | +0.082 / 0.137 | +0.022 / 0.068 | +0.087 / 0.129 | -0.002 / 0.082 |
| `ELMCRK_RN->HB_NORTH` | p_down | 60 | -0.027 / 0.027 | -0.016 / 0.035 | -0.031 / 0.026 | -0.008 / 0.042 | -0.026 / 0.025 |
| `HB_PAN->HB_NORTH` | p_up | 40 | -0.057 / 0.036 | +0.027 / 0.034 | +0.013 / 0.041 | +0.022 / 0.033 | -0.006 / 0.044 |
| `HB_PAN->HB_NORTH` | p_down | 10 | +0.023 / 0.016 | +0.016 / 0.011 | +0.022 / 0.011 | +0.021 / 0.012 | +0.016 / 0.010 |
| `HB_SOUTH->HB_HOUSTON` | p_up | 35 | +0.008 / 0.064 | -0.006 / 0.040 | +0.002 / 0.036 | -0.008 / 0.035 | -0.015 / 0.035 |
| `HB_SOUTH->HB_HOUSTON` | p_down | 23 | -0.216 / 0.014 | -0.090 / 0.016 | -0.090 / 0.015 | -0.068 / 0.017 | -0.094 / 0.016 |
| `HB_WEST->HB_NORTH` | p_up | 26 | -0.152 / 0.022 | -0.022 / 0.029 | -0.068 / 0.018 | +0.004 / 0.027 | -0.066 / 0.024 |
| `HB_WEST->HB_NORTH` | p_down | 28 | -0.025 / 0.015 | -0.012 / 0.013 | -0.002 / 0.023 | -0.009 / 0.017 | -0.007 / 0.013 |
| `LZ_WEST->HB_WEST` | p_up | 4 | -0.015 / 0.003 | -0.004 / 0.003 | -0.000 / 0.003 | +0.003 / 0.003 | +0.005 / 0.005 |
| `LZ_WEST->HB_WEST` | p_down | 38 | -0.010 / 0.026 | -0.001 / 0.031 | -0.000 / 0.028 | +0.001 / 0.028 | +0.006 / 0.037 |

## Scarcity (Brier skill vs climatology / PR-AUC)

| target | events | clim PR-AUC | fundamentals | plus_a | plus_b | plus_ab | placebo_ab |
|---|---|---|---|---|---|---|---|
| `HB_NORTH:rt_da_gt_100` | 11 | 0.035 | -0.050 / 0.018 | -0.107 / 0.025 | -0.062 / 0.033 | -0.074 / 0.037 | -0.049 / 0.046 |
| `HB_NORTH:rt_da_gt_50` | 30 | 0.028 | -0.140 / 0.081 | -0.111 / 0.118 | -0.024 / 0.115 | -0.048 / 0.118 | -0.098 / 0.157 |
| `HB_NORTH:rt_gt_p95` | 169 | 0.069 | -0.168 / 0.100 | -0.070 / 0.124 | -0.120 / 0.108 | -0.063 / 0.123 | -0.221 / 0.096 |
| `HB_WEST:rt_da_gt_100` | 15 | 0.025 | -0.106 / 0.027 | -0.094 / 0.037 | -0.048 / 0.032 | -0.130 / 0.041 | -0.070 / 0.035 |
| `HB_WEST:rt_da_gt_50` | 29 | 0.040 | +0.001 / 0.093 | +0.051 / 0.118 | +0.027 / 0.133 | +0.032 / 0.111 | +0.079 / 0.174 |
| `HB_WEST:rt_gt_p95` | 193 | 0.074 | -0.120 / 0.134 | +0.053 / 0.192 | -0.032 / 0.150 | +0.055 / 0.192 | -0.089 / 0.146 |

## Worst large-move path-days for the augmented model

- 2026-07-22 `ELMCRK_RN->HB_NORTH`: loss 223 (fundamentals 260), max |DART| $274, mean DART $-15.6 vs predicted median $8.4. Messages: No sudden loss of generation greater than 450 MW occurred on July 20, 2026.
- 2026-08-24 `ELMCRK_RN->HB_NORTH`: loss 204 (fundamentals 213), max |DART| $180, mean DART $-4.5 vs predicted median $0.9. Messages: No sudden loss of generation greater than 450 MW occurred on August 22, 2026.
- 2026-08-26 `ELMCRK_RN->HB_NORTH`: loss 195 (fundamentals 217), max |DART| $149, mean DART $-16.4 vs predicted median $0.6. Messages: no messages in the 24 h before the decision
- 2026-08-26 `HB_WEST->HB_NORTH`: loss 179 (fundamentals 180), max |DART| $123, mean DART $-15.3 vs predicted median $0.4. Messages: no messages in the 24 h before the decision
- 2026-05-02 `LZ_WEST->HB_WEST`: loss 174 (fundamentals 173), max |DART| $152, mean DART $-8.7 vs predicted median $2.0. Messages: No sudden loss of generation greater than 450 MW occurred on April 30, 2026.
- 2026-05-02 `HB_WEST->HB_NORTH`: loss 164 (fundamentals 154), max |DART| $119, mean DART $-12.6 vs predicted median $0.3. Messages: No sudden loss of generation greater than 450 MW occurred on April 30, 2026.
- 2026-06-18 `ELMCRK_RN->HB_NORTH`: loss 143 (fundamentals 148), max |DART| $46, mean DART $-10.8 vs predicted median $9.3. Messages: CM-ASM-NOTF AS_TYPE: Non-Spin, DEPLOY_MW: 1083.3, BEGIN_TIME: 2026-06-16 20:46:47, END_TIME: 2026-06-16 23:59:59, DURATION: 3 HRS 13 MINS;; At 20:46 approximately 1083.3 MW of Non-Spin has been deployed, anticipated duration is 23:59.; CM-ASM-NOTF AS_TYPE: Non-Spin, DEPLOY_MW: 780.8, BEGIN_TIME: 2026-06-16 21:00:53, END_TIME: 2026-06-16 23:59:59, DURATION: 2 HRS 59 MINS;; CM-ASM-NOTF AS_TYPE: Non-Spin, DEPLOY_MW: 17.3, BEGIN_TIME: 2026-06-16 21:20:53, END_TIME: 2026-06-16 23:59:59, DURATION: 2 HRS 39 MINS;
- 2026-08-26 `HB_PAN->HB_NORTH`: loss 124 (fundamentals 129), max |DART| $86, mean DART $-10.9 vs predicted median $0.2. Messages: no messages in the 24 h before the decision
- 2026-07-22 `HB_PAN->HB_NORTH`: loss 124 (fundamentals 116), max |DART| $85, mean DART $5.8 vs predicted median $2.1. Messages: No sudden loss of generation greater than 450 MW occurred on July 20, 2026.
- 2026-08-20 `ELMCRK_RN->HB_NORTH`: loss 122 (fundamentals 122), max |DART| $161, mean DART $-4.7 vs predicted median $1.5. Messages: On August 18, 2026, a sudden loss of generation occurred at 05:57 totaling 656 MW. Frequency declined to 59.961 Hz, ERCOT load was 60,414 MW
