# Side project 1: event study, screen

Window 2025-12-07 to 2026-08-31 (outcomes public before the lockbox began). Registration `config/side_events.yaml` (hash `4c74c5678da80fc9`), written before this run. Trial `938cff112d0eab9e`.

Effect: mean over event days of (outcome minus the same-month mean on non-event days). Circular 7-day block bootstrap, 2000 draws. A combination passes the screen when its Bonferroni interval over all 48 tests excludes zero.

**0 of 48 combinations pass the screen.**

| event | path | outcome | days | event days | effect | 95% CI | Bonferroni CI | passes |
|---|---|---|---|---|---|---|---|---|
| outage_new_zone | `HB_WEST->HB_NORTH` | mean_dart | 255 | 25 | -2.677 | [-6.444, +0.179] | [-9.274, +1.239] | no |
| outage_new_zone | `HB_WEST->HB_NORTH` | large_move | 255 | 25 | +0.028 | [-0.188, +0.179] | [-0.291, +0.238] | no |
| outage_new_zone | `HB_WEST->HB_NORTH` | market_loss | 255 | 25 | +0.061 | [-1.115, +0.785] | [-1.892, +1.216] | no |
| outage_new_zone | `HB_SOUTH->HB_HOUSTON` | mean_dart | 255 | 23 | -1.798 | [-3.184, -0.311] | [-4.006, +1.059] | no |
| outage_new_zone | `HB_SOUTH->HB_HOUSTON` | large_move | 255 | 23 | +0.062 | [-0.156, +0.262] | [-0.286, +0.384] | no |
| outage_new_zone | `HB_SOUTH->HB_HOUSTON` | market_loss | 255 | 23 | -0.080 | [-0.562, +0.343] | [-1.256, +0.616] | no |
| outage_new_zone | `HB_PAN->HB_NORTH` | mean_dart | 255 | 26 | -2.027 | [-4.834, +0.334] | [-6.549, +1.402] | no |
| outage_new_zone | `HB_PAN->HB_NORTH` | large_move | 255 | 26 | +0.201 | [-0.016, +0.422] | [-0.206, +0.570] | no |
| outage_new_zone | `HB_PAN->HB_NORTH` | market_loss | 255 | 26 | -0.304 | [-1.096, +0.250] | [-1.688, +0.470] | no |
| outage_new_zone | `LZ_WEST->HB_WEST` | mean_dart | 255 | 23 | +0.519 | [-0.601, +1.579] | [-1.314, +2.301] | no |
| outage_new_zone | `LZ_WEST->HB_WEST` | large_move | 255 | 23 | +0.028 | [-0.112, +0.161] | [-0.175, +0.258] | no |
| outage_new_zone | `LZ_WEST->HB_WEST` | market_loss | 255 | 23 | -0.281 | [-0.714, -0.025] | [-1.195, +0.073] | no |
| constraint_notice_zone | `HB_WEST->HB_NORTH` | mean_dart | 255 | 28 | +2.453 | [-0.063, +6.727] | [-1.051, +9.950] | no |
| constraint_notice_zone | `HB_WEST->HB_NORTH` | large_move | 255 | 28 | -0.163 | [-0.348, +0.046] | [-0.628, +0.700] | no |
| constraint_notice_zone | `HB_WEST->HB_NORTH` | market_loss | 255 | 28 | -0.424 | [-1.181, +0.296] | [-2.229, +1.184] | no |
| constraint_notice_zone | `HB_SOUTH->HB_HOUSTON` | mean_dart | 255 | 0 | too few events | | | |
| constraint_notice_zone | `HB_SOUTH->HB_HOUSTON` | large_move | 255 | 0 | too few events | | | |
| constraint_notice_zone | `HB_SOUTH->HB_HOUSTON` | market_loss | 255 | 0 | too few events | | | |
| constraint_notice_zone | `HB_PAN->HB_NORTH` | mean_dart | 255 | 14 | +3.326 | [-4.031, +15.138] | [-7.994, +29.309] | no |
| constraint_notice_zone | `HB_PAN->HB_NORTH` | large_move | 255 | 14 | +0.125 | [-0.334, +0.556] | [-0.429, +0.905] | no |
| constraint_notice_zone | `HB_PAN->HB_NORTH` | market_loss | 255 | 14 | +0.858 | [-1.403, +3.904] | [-2.367, +7.501] | no |
| constraint_notice_zone | `LZ_WEST->HB_WEST` | mean_dart | 255 | 28 | +0.685 | [-0.383, +2.558] | [-1.125, +4.815] | no |
| constraint_notice_zone | `LZ_WEST->HB_WEST` | large_move | 255 | 28 | -0.222 | [-0.488, +0.007] | [-0.676, +0.083] | no |
| constraint_notice_zone | `LZ_WEST->HB_WEST` | market_loss | 255 | 28 | -0.858 | [-1.629, -0.210] | [-2.943, +0.024] | no |
| ruc_zone | `HB_WEST->HB_NORTH` | mean_dart | 122 | 117 | +0.268 | [-3.049, +7.737] | [-4.168, +13.586] | no |
| ruc_zone | `HB_WEST->HB_NORTH` | large_move | 122 | 117 | +0.018 | [-0.628, +0.300] | [-1.000, +0.393] | no |
| ruc_zone | `HB_WEST->HB_NORTH` | market_loss | 122 | 117 | -0.167 | [-2.391, +0.923] | [-5.183, +1.441] | no |
| ruc_zone | `HB_SOUTH->HB_HOUSTON` | mean_dart | 122 | 98 | -1.012 | [-3.090, +1.504] | [-5.042, +2.894] | no |
| ruc_zone | `HB_SOUTH->HB_HOUSTON` | large_move | 122 | 98 | +0.056 | [-0.190, +0.334] | [-0.423, +0.457] | no |
| ruc_zone | `HB_SOUTH->HB_HOUSTON` | market_loss | 122 | 98 | +0.015 | [-0.470, +0.464] | [-0.797, +0.644] | no |
| ruc_zone | `HB_PAN->HB_NORTH` | mean_dart | 122 | 12 | -0.766 | [-2.468, +0.955] | [-3.597, +3.004] | no |
| ruc_zone | `HB_PAN->HB_NORTH` | large_move | 122 | 12 | -0.205 | [-0.507, +0.084] | [-0.667, +0.250] | no |
| ruc_zone | `HB_PAN->HB_NORTH` | market_loss | 122 | 12 | +0.545 | [-0.226, +1.376] | [-0.564, +1.908] | no |
| ruc_zone | `LZ_WEST->HB_WEST` | mean_dart | 122 | 114 | -0.628 | [-2.456, +4.420] | [-3.812, +8.834] | no |
| ruc_zone | `LZ_WEST->HB_WEST` | large_move | 122 | 114 | +0.008 | [-0.361, +0.176] | [-0.875, +0.286] | no |
| ruc_zone | `LZ_WEST->HB_WEST` | market_loss | 122 | 114 | -0.100 | [-2.707, +0.515] | [-6.883, +0.677] | no |
| grid_stress | `HB_WEST->HB_NORTH` | mean_dart | 217 | 30 | -0.153 | [-3.529, +1.128] | [-6.673, +1.842] | no |
| grid_stress | `HB_WEST->HB_NORTH` | large_move | 217 | 30 | +0.108 | [-0.122, +0.305] | [-0.245, +0.435] | no |
| grid_stress | `HB_WEST->HB_NORTH` | market_loss | 217 | 30 | -0.200 | [-1.663, +0.358] | [-2.986, +0.690] | no |
| grid_stress | `HB_SOUTH->HB_HOUSTON` | mean_dart | 217 | 30 | +0.785 | [-1.174, +5.694] | [-2.201, +10.398] | no |
| grid_stress | `HB_SOUTH->HB_HOUSTON` | large_move | 217 | 30 | +0.133 | [-0.069, +0.304] | [-0.161, +0.417] | no |
| grid_stress | `HB_SOUTH->HB_HOUSTON` | market_loss | 217 | 30 | -0.417 | [-4.569, +0.711] | [-8.798, +1.170] | no |
| grid_stress | `HB_PAN->HB_NORTH` | mean_dart | 217 | 30 | -1.090 | [-5.377, +0.796] | [-9.984, +1.694] | no |
| grid_stress | `HB_PAN->HB_NORTH` | large_move | 217 | 30 | +0.018 | [-0.185, +0.172] | [-0.265, +0.292] | no |
| grid_stress | `HB_PAN->HB_NORTH` | market_loss | 217 | 30 | -0.479 | [-2.432, +0.066] | [-4.130, +0.312] | no |
| grid_stress | `LZ_WEST->HB_WEST` | mean_dart | 217 | 30 | -0.333 | [-2.070, +0.729] | [-3.187, +1.246] | no |
| grid_stress | `LZ_WEST->HB_WEST` | large_move | 217 | 30 | +0.023 | [-0.109, +0.179] | [-0.197, +0.273] | no |
| grid_stress | `LZ_WEST->HB_WEST` | market_loss | 217 | 30 | +0.083 | [-0.381, +0.521] | [-0.797, +0.914] | no |

Units: mean_dart in $/MWh; large_move in share of days; market_loss in pinball.
