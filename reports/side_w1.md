# Side project 2, W1: NOAA GEFS ensemble mean and spread, screen

Walk-forward months 2026-05, 2026-06, 2026-07, 2026-08 (outcomes public before the lockbox began). Market-anchored model with `stage5b.lgbm` settings. Registration `config/side_weather_w1.yaml` (hash `fd0f34ff03996f68`), written before this run. Trial `c017c13d96d1d85c`.

Note: 1 of 268 delivery days had no GEFS run posted before the decision (or failed to download); their W1 features are missing.

Note: Wind is at 10 m, not hub height; the spread files have no 80-100 m wind.

## Gate

| core path | W1 beats fundamentals | placebo gain vanishes |
|---|---|---|
| `HB_WEST->HB_NORTH` | no | yes |
| `HB_SOUTH->HB_HOUSTON` | yes | yes |
| `HB_PAN->HB_NORTH` | no | yes |
| `LZ_WEST->HB_WEST` | no | yes |

**W1 screen: FAIL** (need 3 of 4 on each column; counts {'gain': 1, 'placebo_gain_vanishes': 4}).

## Pinball skill (95% day-block bootstrap)

| path | days | variant | pinball | vs fundamentals | DM p | vs market_dist | 90% coverage |
|---|---|---|---|---|---|---|---|
| `ELMCRK_RN->HB_NORTH` | 123 | fundamentals | 1.939 | - | - | -0.179 [-0.318, -0.080] | 0.91 |
| `ELMCRK_RN->HB_NORTH` | 123 | plus_w1 | 1.871 | +0.035 [+0.003, +0.071] | 0.036 | -0.137 [-0.262, -0.046] | 0.92 |
| `ELMCRK_RN->HB_NORTH` | 123 | placebo_w1 | 1.912 | +0.014 [-0.001, +0.033] | 0.082 | -0.162 [-0.287, -0.071] | 0.91 |
| `ELMCRK_RN->HB_NORTH` | | market_dist | 1.645 | | | | 0.85 |
| `HB_PAN->HB_NORTH` | 123 | fundamentals | 1.423 | - | - | -0.063 [-0.117, -0.018] | 0.89 |
| `HB_PAN->HB_NORTH` | 123 | plus_w1 | 1.391 | +0.022 [-0.005, +0.048] | 0.094 | -0.040 [-0.074, -0.010] | 0.89 |
| `HB_PAN->HB_NORTH` | 123 | placebo_w1 | 1.414 | +0.006 [-0.007, +0.017] | 0.312 | -0.057 [-0.108, -0.014] | 0.88 |
| `HB_PAN->HB_NORTH` | | market_dist | 1.338 | | | | 0.88 |
| `HB_SOUTH->HB_HOUSTON` | 123 | fundamentals | 1.324 | - | - | -0.119 [-0.188, -0.060] | 0.92 |
| `HB_SOUTH->HB_HOUSTON` | 123 | plus_w1 | 1.294 | +0.023 [+0.005, +0.040] | 0.009 | -0.094 [-0.159, -0.036] | 0.91 |
| `HB_SOUTH->HB_HOUSTON` | 123 | placebo_w1 | 1.330 | -0.004 [-0.014, +0.004] | 0.380 | -0.124 [-0.192, -0.064] | 0.93 |
| `HB_SOUTH->HB_HOUSTON` | | market_dist | 1.183 | | | | 0.86 |
| `HB_WEST->HB_NORTH` | 123 | fundamentals | 1.475 | - | - | -0.075 [-0.138, -0.023] | 0.87 |
| `HB_WEST->HB_NORTH` | 123 | plus_w1 | 1.447 | +0.019 [-0.013, +0.055] | 0.281 | -0.054 [-0.094, -0.022] | 0.87 |
| `HB_WEST->HB_NORTH` | 123 | placebo_w1 | 1.476 | -0.001 [-0.017, +0.016] | 0.928 | -0.076 [-0.130, -0.030] | 0.87 |
| `HB_WEST->HB_NORTH` | | market_dist | 1.372 | | | | 0.87 |
| `LZ_WEST->HB_WEST` | 123 | fundamentals | 0.995 | - | - | +0.039 [+0.009, +0.068] | 0.87 |
| `LZ_WEST->HB_WEST` | 123 | plus_w1 | 0.994 | +0.001 [-0.012, +0.013] | 0.864 | +0.040 [+0.007, +0.069] | 0.86 |
| `LZ_WEST->HB_WEST` | 123 | placebo_w1 | 0.991 | +0.005 [-0.006, +0.014] | 0.359 | +0.043 [+0.019, +0.068] | 0.87 |
| `LZ_WEST->HB_WEST` | | market_dist | 1.035 | | | | 0.83 |

W1 features (39): `w1_cloud_FarWest`, `w1_cloud_North`, `w1_cloud_spread_FarWest`, `w1_cloud_spread_FarWest_day`, `w1_cloud_spread_North`, `w1_cloud_spread_North_day`, `w1_dswrf_FarWest`, `w1_dswrf_North`, `w1_dswrf_spread_FarWest`, `w1_dswrf_spread_FarWest_day`, `w1_dswrf_spread_North`, `w1_dswrf_spread_North_day`, `w1_temp_Houston`, `w1_temp_North`, `w1_temp_South`, `w1_temp_West`, `w1_temp_spread_Houston`, `w1_temp_spread_Houston_day`, `w1_temp_spread_North`, `w1_temp_spread_North_day`, `w1_temp_spread_South`, `w1_temp_spread_South_day`, `w1_temp_spread_West`, `w1_temp_spread_West_day`, `w1_wind_speed_Coastal`, `w1_wind_speed_North`, `w1_wind_speed_Panhandle`, `w1_wind_speed_South`, `w1_wind_speed_West`, `w1_wind_spread_Coastal`, `w1_wind_spread_Coastal_day`, `w1_wind_spread_North`, `w1_wind_spread_North_day`, `w1_wind_spread_Panhandle`, `w1_wind_spread_Panhandle_day`, `w1_wind_spread_South`, `w1_wind_spread_South_day`, `w1_wind_spread_West`, `w1_wind_spread_West_day`
