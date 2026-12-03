# Stage 5b: market-anchored models, development (Feb-Apr)

Every quantile model starts from the market distribution (climatology re-centred on zero) and learns only the shift, with the damped settings fixed in `stage5b.lgbm`. Trial `a4128678f48b996c`. Gate G1' fixed in config before any Stage 5b result.

## Gate G1'

| core path | beats market_dist | text gain over anchored fundamentals | placebo gain vanishes |
|---|---|---|---|
| `HB_WEST->HB_NORTH` | no | no | yes |
| `HB_SOUTH->HB_HOUSTON` | no | no | yes |
| `HB_PAN->HB_NORTH` | no | no | yes |
| `LZ_WEST->HB_WEST` | no | no | yes |

**G1': FAIL** (need 3 of 4 on each column; counts {'beats_market_dist': 0, 'text_gain': 0, 'placebo_gain_vanishes': 4}).

## Pinball skill

### `ELMCRK_RN->HB_NORTH` (89 days, 28 large-move days)

| variant | pinball | vs market_dist | vs fundamentals | DM p vs fundamentals | 90% cov |
|---|---|---|---|---|---|
| fundamentals | 2.379 | -0.091 [-0.151, -0.046] | - | - | 0.83 |
| plus_a | 2.486 | -0.140 [-0.232, -0.075] | -0.045 [-0.085, -0.019] | 0.003 | 0.83 |
| plus_b | 2.410 | -0.105 [-0.177, -0.058] | -0.013 [-0.047, +0.009] | 0.295 | 0.86 |
| plus_ab | 2.463 | -0.129 [-0.208, -0.066] | -0.035 [-0.069, -0.007] | 0.020 | 0.87 |
| placebo_ab | 2.590 | -0.187 [-0.311, -0.106] | -0.089 [-0.152, -0.046] | 0.000 | 0.88 |
| market_dist | 2.181 | | | | 0.86 |

### `HB_PAN->HB_NORTH` (89 days, 36 large-move days)

| variant | pinball | vs market_dist | vs fundamentals | DM p vs fundamentals | 90% cov |
|---|---|---|---|---|---|
| fundamentals | 2.306 | +0.020 [+0.002, +0.043] | - | - | 0.81 |
| plus_a | 2.318 | +0.015 [-0.003, +0.037] | -0.005 [-0.019, +0.007] | 0.421 | 0.82 |
| plus_b | 2.309 | +0.019 [-0.003, +0.045] | -0.001 [-0.007, +0.006] | 0.700 | 0.81 |
| plus_ab | 2.314 | +0.016 [-0.001, +0.037] | -0.004 [-0.020, +0.012] | 0.658 | 0.83 |
| placebo_ab | 2.334 | +0.008 [-0.020, +0.040] | -0.012 [-0.026, +0.004] | 0.216 | 0.82 |
| market_dist | 2.353 | | | | 0.84 |

### `HB_SOUTH->HB_HOUSTON` (89 days, 28 large-move days)

| variant | pinball | vs market_dist | vs fundamentals | DM p vs fundamentals | 90% cov |
|---|---|---|---|---|---|
| fundamentals | 1.641 | +0.006 [-0.037, +0.038] | - | - | 0.81 |
| plus_a | 1.657 | -0.004 [-0.042, +0.027] | -0.009 [-0.027, +0.010] | 0.313 | 0.83 |
| plus_b | 1.655 | -0.003 [-0.049, +0.032] | -0.009 [-0.017, -0.001] | 0.028 | 0.80 |
| plus_ab | 1.664 | -0.008 [-0.048, +0.022] | -0.014 [-0.030, +0.002] | 0.098 | 0.83 |
| placebo_ab | 1.638 | +0.008 [-0.027, +0.035] | +0.002 [-0.011, +0.018] | 0.756 | 0.86 |
| market_dist | 1.650 | | | | 0.80 |

### `HB_WEST->HB_NORTH` (89 days, 31 large-move days)

| variant | pinball | vs market_dist | vs fundamentals | DM p vs fundamentals | 90% cov |
|---|---|---|---|---|---|
| fundamentals | 2.237 | +0.005 [-0.016, +0.025] | - | - | 0.81 |
| plus_a | 2.282 | -0.015 [-0.040, +0.006] | -0.020 [-0.032, -0.009] | 0.002 | 0.80 |
| plus_b | 2.239 | +0.004 [-0.017, +0.025] | -0.001 [-0.008, +0.010] | 0.851 | 0.81 |
| plus_ab | 2.274 | -0.012 [-0.034, +0.012] | -0.016 [-0.031, +0.001] | 0.066 | 0.80 |
| placebo_ab | 2.254 | -0.003 [-0.025, +0.019] | -0.008 [-0.019, +0.003] | 0.169 | 0.82 |
| market_dist | 2.247 | | | | 0.84 |

### `LZ_WEST->HB_WEST` (89 days, 13 large-move days)

| variant | pinball | vs market_dist | vs fundamentals | DM p vs fundamentals | 90% cov |
|---|---|---|---|---|---|
| fundamentals | 1.174 | +0.001 [-0.024, +0.031] | - | - | 0.82 |
| plus_a | 1.175 | -0.000 [-0.025, +0.021] | -0.001 [-0.023, +0.015] | 0.881 | 0.84 |
| plus_b | 1.186 | -0.009 [-0.036, +0.019] | -0.011 [-0.034, +0.006] | 0.283 | 0.83 |
| plus_ab | 1.181 | -0.004 [-0.028, +0.017] | -0.006 [-0.032, +0.014] | 0.604 | 0.84 |
| placebo_ab | 1.171 | +0.003 [-0.018, +0.030] | +0.002 [-0.006, +0.011] | 0.646 | 0.84 |
| market_dist | 1.175 | | | | 0.85 |

## Grouped permutation importance (plus_ab)

| path | forecasts | market_lags | congestion | calendar | text_a_messages | text_a_outages | text_b_embeddings |
|---|---|---|---|---|---|---|---|
| `HB_WEST->HB_NORTH` | +0.081 | +0.002 | +0.006 | +0.002 | -0.002 | -0.012 | -0.010 |
| `HB_SOUTH->HB_HOUSTON` | +0.052 | -0.000 | -0.001 | -0.001 | +0.002 | +0.017 | +0.003 |
| `HB_PAN->HB_NORTH` | +0.099 | +0.007 | +0.006 | +0.000 | +0.005 | +0.010 | -0.001 |
| `LZ_WEST->HB_WEST` | +0.013 | +0.004 | -0.003 | +0.001 | +0.003 | -0.003 | -0.002 |
| `ELMCRK_RN->HB_NORTH` | +0.080 | +0.004 | +0.003 | -0.003 | +0.003 | -0.014 | -0.011 |
