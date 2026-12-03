# Stage 3 walk-forward: fundamentals only

Test months 2026-05, 2026-06, 2026-07, 2026-08 (to 2026-08-31); expanding window from 2025-12-05; retrained monthly; purge 2 days and targets public before the month's first decision. Lockbox 2026-09-01 to 2026-11-24 not read. Trial `6e010c9a66d0a8ea`.

Hyperparameters fixed in config, not tuned on these months. `market_dist` is the fair market benchmark: climatology's DART spread re-centred so its median is 0 (RT = DA in the middle).

## DART quantiles (pinball, lower is better)

| path | hours | LightGBM | ridge | QRF | RT=DA | market_dist | climatology | persistence | LGBM skill vs market_dist | LGBM 90% cov | LGBM 50% cov |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `ELMCRK_RN->HB_NORTH` | 2950 | 2.555 | 4.655 | 2.371 | 2.168 | 1.644 | 1.633 | 3.472 | -0.554 | 0.93 | 0.61 |
| `HB_PAN->HB_NORTH` | 2950 | 1.572 | 1.749 | 1.708 | 1.816 | 1.339 | 1.332 | 2.843 | -0.174 | 0.91 | 0.59 |
| `HB_SOUTH->HB_HOUSTON` | 2950 | 1.459 | 1.767 | 1.496 | 1.692 | 1.183 | 1.200 | 2.714 | -0.234 | 0.94 | 0.62 |
| `HB_WEST->HB_NORTH` | 2950 | 1.575 | 1.664 | 1.722 | 1.867 | 1.373 | 1.379 | 3.007 | -0.147 | 0.90 | 0.58 |
| `LZ_WEST->HB_WEST` | 2950 | 0.979 | 1.120 | 1.039 | 1.405 | 1.037 | 1.015 | 2.054 | +0.056 | 0.85 | 0.54 |

On days with an hour of |DART| >= $20 only:

| path | days | LightGBM | QRF | market_dist | climatology |
|---|---|---|---|---|---|
| `ELMCRK_RN->HB_NORTH` | 41 | 3.469 | 3.411 | 2.924 | 2.900 |
| `HB_PAN->HB_NORTH` | 25 | 2.463 | 2.471 | 2.516 | 2.511 |
| `HB_SOUTH->HB_HOUSTON` | 29 | 2.288 | 2.285 | 2.209 | 2.223 |
| `HB_WEST->HB_NORTH` | 27 | 2.741 | 2.906 | 2.661 | 2.677 |
| `LZ_WEST->HB_WEST` | 16 | 2.613 | 2.666 | 2.711 | 2.775 |

By month (LightGBM / market_dist):

- `ELMCRK_RN->HB_NORTH`: 2026-05 2.62 / 1.64; 2026-06 3.00 / 1.68; 2026-07 2.47 / 1.20; 2026-08 2.14 / 2.06
- `HB_PAN->HB_NORTH`: 2026-05 1.73 / 1.59; 2026-06 1.91 / 1.53; 2026-07 1.30 / 0.96; 2026-08 1.36 / 1.28
- `HB_SOUTH->HB_HOUSTON`: 2026-05 1.72 / 1.23; 2026-06 1.50 / 1.17; 2026-07 1.40 / 1.27; 2026-08 1.22 / 1.05
- `HB_WEST->HB_NORTH`: 2026-05 1.98 / 1.83; 2026-06 1.97 / 1.52; 2026-07 1.15 / 0.90; 2026-08 1.21 / 1.24
- `LZ_WEST->HB_WEST`: 2026-05 1.43 / 1.48; 2026-06 1.03 / 1.07; 2026-07 0.64 / 0.71; 2026-08 0.81 / 0.89

LightGBM rows whose raw quantiles crossed and were sorted: `HB_WEST->HB_NORTH` 1080, `HB_SOUTH->HB_HOUSTON` 1250, `HB_PAN->HB_NORTH` 789, `LZ_WEST->HB_WEST` 796, `ELMCRK_RN->HB_NORTH` 1532

## Two-part tail model (event: DART >= +$20 or <= -$20)

Reference: the training-window event rate.

| path | side | events | base rate | Brier skill | PR-AUC |
|---|---|---|---|---|---|
| `ELMCRK_RN->HB_NORTH` | p_up | 48 | 0.016 | -0.023 | 0.075 |
| `ELMCRK_RN->HB_NORTH` | p_down | 60 | 0.020 | -0.027 | 0.027 |
| `HB_PAN->HB_NORTH` | p_up | 40 | 0.014 | -0.057 | 0.036 |
| `HB_PAN->HB_NORTH` | p_down | 10 | 0.003 | +0.023 | 0.016 |
| `HB_SOUTH->HB_HOUSTON` | p_up | 35 | 0.012 | +0.008 | 0.064 |
| `HB_SOUTH->HB_HOUSTON` | p_down | 23 | 0.008 | -0.216 | 0.014 |
| `HB_WEST->HB_NORTH` | p_up | 26 | 0.009 | -0.152 | 0.022 |
| `HB_WEST->HB_NORTH` | p_down | 28 | 0.009 | -0.025 | 0.015 |
| `LZ_WEST->HB_WEST` | p_up | 4 | 0.001 | -0.015 | 0.003 |
| `LZ_WEST->HB_WEST` | p_down | 38 | 0.013 | -0.010 | 0.026 |

## Scarcity probabilities

| target | hours | events | Brier LGBM | Brier logit | Brier clim | LGBM skill vs clim | PR-AUC LGBM | PR-AUC clim |
|---|---|---|---|---|---|---|---|---|
| `HB_NORTH:rt_da_gt_100` | 2950 | 11 | 0.0039 | 0.0047 | 0.0037 | -0.050 | 0.018 | 0.035 |
| `HB_NORTH:rt_da_gt_50` | 2950 | 30 | 0.0116 | 0.0216 | 0.0102 | -0.140 | 0.081 | 0.028 |
| `HB_NORTH:rt_gt_p95` | 2950 | 169 | 0.0649 | 0.1137 | 0.0555 | -0.168 | 0.100 | 0.069 |
| `HB_WEST:rt_da_gt_100` | 2950 | 15 | 0.0056 | 0.0055 | 0.0051 | -0.106 | 0.027 | 0.025 |
| `HB_WEST:rt_da_gt_50` | 2950 | 29 | 0.0098 | 0.0118 | 0.0098 | +0.001 | 0.093 | 0.040 |
| `HB_WEST:rt_gt_p95` | 2950 | 193 | 0.0709 | 0.0965 | 0.0633 | -0.120 | 0.134 | 0.074 |

LightGBM reliability (mean forecast vs observed):

- `HB_NORTH:rt_da_gt_100`: 0-0.02: n=2870, 0.001 vs 0.003; 0.02-0.05: n=44, 0.032 vs 0.000; 0.05-0.1: n=22, 0.072 vs 0.000; 0.1-0.2: n=10, 0.141 vs 0.100; 0.2-0.5: n=4, 0.284 vs 0.000
- `HB_NORTH:rt_da_gt_50`: 0-0.02: n=2648, 0.002 vs 0.009; 0.02-0.05: n=140, 0.032 vs 0.000; 0.05-0.1: n=83, 0.069 vs 0.012; 0.1-0.2: n=34, 0.143 vs 0.000; 0.2-0.5: n=35, 0.311 vs 0.057; 0.5-1: n=10, 0.725 vs 0.300
- `HB_NORTH:rt_gt_p95`: 0-0.02: n=1531, 0.006 vs 0.027; 0.02-0.05: n=483, 0.033 vs 0.072; 0.05-0.1: n=357, 0.071 vs 0.090; 0.1-0.2: n=264, 0.140 vs 0.095; 0.2-0.5: n=254, 0.321 vs 0.110; 0.5-1: n=61, 0.686 vs 0.131
- `HB_WEST:rt_da_gt_100`: 0-0.02: n=2898, 0.001 vs 0.004; 0.02-0.05: n=27, 0.032 vs 0.037; 0.05-0.1: n=7, 0.075 vs 0.000; 0.1-0.2: n=9, 0.137 vs 0.111; 0.2-0.5: n=6, 0.300 vs 0.000; 0.5-1: n=3, 0.624 vs 0.000
- `HB_WEST:rt_da_gt_50`: 0-0.02: n=2759, 0.002 vs 0.008; 0.02-0.05: n=114, 0.032 vs 0.018; 0.05-0.1: n=37, 0.071 vs 0.027; 0.1-0.2: n=19, 0.149 vs 0.053; 0.2-0.5: n=16, 0.318 vs 0.125; 0.5-1: n=5, 0.678 vs 0.400
- `HB_WEST:rt_gt_p95`: 0-0.02: n=1725, 0.005 vs 0.026; 0.02-0.05: n=343, 0.032 vs 0.085; 0.05-0.1: n=224, 0.072 vs 0.116; 0.1-0.2: n=262, 0.148 vs 0.149; 0.2-0.5: n=304, 0.318 vs 0.122; 0.5-1: n=92, 0.632 vs 0.196

Features (40): `da_spread_mean7_he`, `da_spread_prev`, `dam_prev_n_binding`, `dam_prev_shadow_sum`, `dart_lag`, `dart_mean7_he`, `dart_recent6h`, `dart_std7_he`, `dow`, `evening_ramp`, `he`, `holiday_or_weekend`, `load_houston`, `load_north`, `load_south`, `load_sys`, `load_sys_rev`, `load_west`, `month`, `netload_ramp`, `netload_sys`, `netload_sys_daymax`, `netload_sys_rev`, `netload_west`, `netload_west_rev`, `rt_spread_lag`, `rt_spread_recent6h`, `sced_n_binding`, `sced_shadow_max`, `sced_shadow_mean`, `solar_farwest`, `solar_sys`, `solar_sys_rev`, `wind_coastal`, `wind_pan`, `wind_south`, `wind_sys`, `wind_sys_daymin`, `wind_sys_rev`, `wind_west`
