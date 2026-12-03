# Side project 2, W0: ERCOT's own forecast uncertainty, screen

Walk-forward months 2026-05, 2026-06, 2026-07, 2026-08 (outcomes public before the lockbox began). Market-anchored model with `stage5b.lgbm` settings. Registration `config/side_weather_w0.yaml` (hash `999365fde93f47bb`), written before this run. Trial `aad8ad6bea87ccb2`.

Note: ERCOT's actual generation (GEN) includes curtailment, so `recent error` mixes forecast misses with output that was cut back.

## Gate

| core path | W0 beats fundamentals | placebo gain vanishes |
|---|---|---|
| `HB_WEST->HB_NORTH` | no | yes |
| `HB_SOUTH->HB_HOUSTON` | no | yes |
| `HB_PAN->HB_NORTH` | yes | yes |
| `LZ_WEST->HB_WEST` | no | yes |

**W0 screen: FAIL** (need 3 of 4 on each column; counts {'w0_gain': 1, 'placebo_gain_vanishes': 4}).

## Pinball skill (95% day-block bootstrap)

| path | days | variant | pinball | vs fundamentals | DM p | vs market_dist | 90% coverage |
|---|---|---|---|---|---|---|---|
| `ELMCRK_RN->HB_NORTH` | 123 | fundamentals | 1.939 | - | - | -0.179 [-0.318, -0.080] | 0.91 |
| `ELMCRK_RN->HB_NORTH` | 123 | plus_w0 | 1.932 | +0.004 [-0.015, +0.020] | 0.656 | -0.174 [-0.317, -0.070] | 0.93 |
| `ELMCRK_RN->HB_NORTH` | 123 | placebo_w0 | 1.940 | -0.000 [-0.015, +0.016] | 0.979 | -0.179 [-0.313, -0.077] | 0.92 |
| `ELMCRK_RN->HB_NORTH` | | market_dist | 1.645 | | | | 0.85 |
| `HB_PAN->HB_NORTH` | 123 | fundamentals | 1.423 | - | - | -0.063 [-0.117, -0.018] | 0.89 |
| `HB_PAN->HB_NORTH` | 123 | plus_w0 | 1.384 | +0.027 [+0.007, +0.049] | 0.011 | -0.035 [-0.074, -0.003] | 0.89 |
| `HB_PAN->HB_NORTH` | 123 | placebo_w0 | 1.431 | -0.006 [-0.017, +0.003] | 0.211 | -0.070 [-0.129, -0.021] | 0.88 |
| `HB_PAN->HB_NORTH` | | market_dist | 1.338 | | | | 0.88 |
| `HB_SOUTH->HB_HOUSTON` | 123 | fundamentals | 1.324 | - | - | -0.119 [-0.188, -0.060] | 0.92 |
| `HB_SOUTH->HB_HOUSTON` | 123 | plus_w0 | 1.306 | +0.014 [-0.002, +0.027] | 0.066 | -0.104 [-0.175, -0.042] | 0.91 |
| `HB_SOUTH->HB_HOUSTON` | 123 | placebo_w0 | 1.320 | +0.003 [-0.006, +0.013] | 0.454 | -0.116 [-0.179, -0.059] | 0.92 |
| `HB_SOUTH->HB_HOUSTON` | | market_dist | 1.183 | | | | 0.86 |
| `HB_WEST->HB_NORTH` | 123 | fundamentals | 1.475 | - | - | -0.075 [-0.138, -0.023] | 0.87 |
| `HB_WEST->HB_NORTH` | 123 | plus_w0 | 1.477 | -0.001 [-0.018, +0.016] | 0.870 | -0.077 [-0.134, -0.030] | 0.89 |
| `HB_WEST->HB_NORTH` | 123 | placebo_w0 | 1.478 | -0.002 [-0.015, +0.011] | 0.805 | -0.077 [-0.148, -0.018] | 0.88 |
| `HB_WEST->HB_NORTH` | | market_dist | 1.372 | | | | 0.87 |
| `LZ_WEST->HB_WEST` | 123 | fundamentals | 0.995 | - | - | +0.039 [+0.009, +0.068] | 0.87 |
| `LZ_WEST->HB_WEST` | 123 | plus_w0 | 1.008 | -0.013 [-0.027, -0.001] | 0.059 | +0.026 [+0.001, +0.052] | 0.86 |
| `LZ_WEST->HB_WEST` | 123 | placebo_w0 | 0.995 | +0.000 [-0.014, +0.013] | 0.972 | +0.039 [+0.006, +0.070] | 0.88 |
| `LZ_WEST->HB_WEST` | | market_dist | 1.035 | | | | 0.83 |

W0 features (24): `w0_solar_bias7_FarWest`, `w0_solar_bias7_system`, `w0_solar_gap_FarWest`, `w0_solar_gap_FarWest_day`, `w0_solar_gap_SYSTEM_WIDE`, `w0_solar_gap_SYSTEM_WIDE_day`, `w0_solar_mae7_FarWest`, `w0_solar_mae7_system`, `w0_wind_bias7_WEST`, `w0_wind_bias7_system`, `w0_wind_gap_COASTAL`, `w0_wind_gap_COASTAL_day`, `w0_wind_gap_NORTH`, `w0_wind_gap_NORTH_day`, `w0_wind_gap_PANHANDLE`, `w0_wind_gap_PANHANDLE_day`, `w0_wind_gap_SOUTH`, `w0_wind_gap_SOUTH_day`, `w0_wind_gap_SYSTEM_WIDE`, `w0_wind_gap_SYSTEM_WIDE_day`, `w0_wind_gap_WEST`, `w0_wind_gap_WEST_day`, `w0_wind_mae7_WEST`, `w0_wind_mae7_system`
