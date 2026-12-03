# Side project 3: will a constraint bind in real time tomorrow? Screen

Walk-forward months 2026-05, 2026-06, 2026-07, 2026-08 (test days to Aug 30; outcomes published before the lockbox began). Registration `config/side_constraints.yaml` (hash `6017fe1de1c3c58a`), written before this run. Trial `802096dbe504499a`. 2440 constraint-days over 122 days; base rate 34.5%.

**Gate (pooled Brier skill vs the recent 7-day rate, CI lower bound > 0): PASS** — skill +0.249 [+0.171, +0.331].

| forecast | Brier | PR-AUC | model's Brier skill vs it |
|---|---|---|---|
| model (09:40 D-1) | 0.1629 | 0.719 | |
| recent 7-day rate | 0.2170 | 0.515 | +0.249 [+0.171, +0.331] |
| climatology | 0.2246 | 0.463 | +0.275 [+0.219, +0.330] |
| DAM result for D (reference: posted ~12:30 D-1, after the decision) | 0.3824 | 0.463 | +0.574 [+0.526, +0.617] |

## Per constraint (model vs its recent rate)

| constraint | days | days bound | Brier skill vs recent | model PR-AUC |
|---|---|---|---|---|
| `NELRIO` | 122 | 93 | +0.416 | 0.971 |
| `6437__F` | 122 | 65 | +0.246 | 0.772 |
| `NE_LOB` | 122 | 64 | +0.450 | 0.889 |
| `NLARSW_PILONC1_1` | 122 | 64 | -0.059 | 0.697 |
| `E_PASP` | 122 | 63 | +0.091 | 0.694 |
| `6945__A` | 122 | 56 | +0.000 | 0.422 |
| `651__B` | 122 | 55 | +0.498 | 0.840 |
| `LPLMK_LPLNE_1` | 122 | 53 | +0.131 | 0.469 |
| `FORTMA_YELWJC1_1` | 122 | 51 | +0.261 | 0.674 |
| `WESTEX` | 122 | 42 | +0.509 | 0.818 |
| `ASHERT_CATARI1_1` | 122 | 41 | +0.161 | 0.439 |
| `6965__A` | 122 | 33 | +0.476 | 0.816 |
| `HAINE__LA_PAL1_1` | 122 | 32 | +0.087 | 0.575 |
| `PNHNDL` | 122 | 27 | +0.151 | 0.299 |
| `HHGTOM_1` | 122 | 26 | +0.376 | 0.713 |
| `HAMILT_MAVERI1_1` | 122 | 25 | +0.251 | 0.643 |
| `HARGRO_TWINBU1_1` | 122 | 20 | +0.158 | 0.290 |
| `BLESSING_1382` | 122 | 14 | +0.152 | 0.469 |
| `ATSO_SONR1_1` | 122 | 11 | -0.040 | 0.152 |
| `587__A` | 122 | 6 | +0.544 | 0.771 |

## Post-hoc diagnostic (added after the screen; not part of the gate)

The registered baseline ignores whether the constraint had already bound on the morning of D-1. To check the gain isn't just that, a plain logistic regression used only "bound so far on D-1", its share, and the 7-day rate, walked forward on the same folds:

| forecast | Brier | PR-AUC |
|---|---|---|
| simple persistence logistic | 0.1955 | 0.567 |
| model | 0.1629 | 0.719 |

The model's Brier skill over the simple persistence model is **+0.167 [+0.111, +0.223]** (same bootstrap). This was chosen after seeing the screen, so it is a sanity check, not evidence.

Caveat on the DAM reference: constraints are matched by name. Where the DAM uses a different name or contingency for the same element, it is counted as not binding. It is also a 0/1 forecast, which the Brier score penalises. So its row understates how well the market anticipates binding.
