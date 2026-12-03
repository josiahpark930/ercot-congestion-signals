# Stage 0: discovery report (2026-11-24)

Evidence labels: **[M]** measured on ERCOT endpoints tonight; **[P]** read in the June 1, 2026 Nodal Protocols (recheck against the current edition); **[S]** secondary source; **[U]** unverified.

## 1. Directory and machine
- Folder held only the design-spec PDF (13 pages; its prompt matches yours). Not a git repo. No data, code or ERCOT/LLM credentials in the environment (only `ANTHROPIC_BASE_URL`, set by this app).
- Mac M2, 8 GB RAM, 26 GB disk free (87% used), Eastern time. Python 3.12 and 3.13 present; no 3.11, `uv` or `gh`.
- 8 GB is fine for DuckDB and LightGBM and small embedding models. A sleeping laptop is a poor home for a job with a deadline.

## 2. Data audit
Retention means what ERCOT's public file list serves without login. All products below are marked Public.

| Data | Product (report type) | Grain | Published | Retention | Vintages |
|---|---|---|---|---|---|
| RT SPP, all points | NP6-905-CD (12301) | 15 min | ~2 min after interval [M] | 7 d [M] | As-posted files; corrections separate |
| DAM SPP | NP4-190-CD (12331) | hourly | ~12:33 CPT D-1 [M] | 31 d [M] | Same |
| RT / DAM hub+zone history | NP6-785-ER (13061), NP4-180-ER (13060) | 15 min / hourly | weekly | yearly files, 17 each [M] | Final values assumed [U]; **no resource nodes** |
| RT / DAM price corrections | NP4-197-M (13045), NP4-196-M (13044) | event | as needed | ~180 d [M] | Corrected values with publish time |
| Load forecast, model x weather zone | NP3-565-CD (14837) | hourly | HH:30 [M] | 7 d [M] | One file per hour |
| Load forecast, forecast / weather zone | NP3-560-CD (12311), NP3-561-CD (12312) | hourly | HH:30 [M] | 7 d [M] | One file per hour |
| Wind, system / region | NP4-732-CD (13028), NP4-742-CD (14787) | hourly | HH:55:13 [M] | 7 d [M] | One file per hour; also holds actuals |
| Solar, system / region | NP4-737-CD (13483), NP4-745-CD (21809) | hourly | HH:55:15 [M] | 7 d [M] | One file per hour; also holds actuals |
| SCED shadow prices, binding constraints | NP6-86-CD (12302) | SCED run | hourly, HH:05 [M] | 7 d [M] | As-posted |
| DAM shadow prices | NP4-191-CD (12332) | hourly | ~12:35 CPT D-1 [M] | 31 d [M] | As-posted |
| Resource outage capacity (v2) | NP3-233-CD (13103) | hourly | hourly, ~HH:00:48 [M] | 31 d [M] | One file per hour |
| Unplanned Resource Outages | NP1-346-ER (22912) | daily xlsx | ~05:01 CPT [M] | 31 d [M] | Snapshot of third day before posting |

**Deeper history: verified with API access on 2026-11-24.** The ERCOT Public API archive lists the original posted files with post times across the whole window, Dec 5, 2025 to Nov 24, 2026 (355 days). Section 9 has the results and supersedes the [U] and "fallback" remarks elsewhere about archive history.

**Candidate points:** hub/zone history is available. Resource nodes have history only through the API archive, and need a name-continuity check against the Settlement Points List (report 10008 publishes about weekly [M]). I did not look at any DART values, so path selection stays train-only.

**Known gaps and traps**
- Wind/solar files combine actuals and forecasts: parse as separate series, both stamped with the file's publish time.
- Both 2026 DST days (Mar 8, Nov 1) fall inside the window, so DST fixtures can be real files.
- DAM results for D-1 come from the ~12:33 posting on D-2.
- RT corrections keep only ~180 days publicly. June 2026 and later is being saved now.

### Text: public vs. MIS Secure
| Source | Access | History |
|---|---|---|
| Operations Messages | Public, to-the-second timestamp | **Only the current and five previous months** (Jun–Nov 2026); Dec–May returns an empty page [M] |
| Market Notices | Public by notice ID; the one I checked shows a time of day as well as a date | Individual Dec 2025 and 2021 pages work; the URL for bulk listing by month returned Operations Messages content instead, so bulk enumeration is unsolved |
| Unplanned Resource Outages | Public | 31 d listed; older via API archive [U] |
| Detailed transmission outages | No public feed found | Believed MIS Secure, **not confirmed**. Treat as out of scope |

**Recovering Dec–May Operations Messages from the Wayback Machine** (each capture checked [M]):

| Month | Coverage | Messages |
|---|---|---|
| Dec 2025 | full | 72 |
| Jan 2026 | full | 203 |
| Feb | full | 86 |
| Mar | 1–14 only | 62 |
| Apr | 1–21 only | 68 |
| May | 1–24 only | 79 |

About 33 days remain missing. These must be flagged as missing, not zero-message days.

**The text is thinner than the thesis assumes.** In Jun–Nov there are 728 messages; 152 are "no sudden loss" boilerplate and many others are templated Non-Spin notices. Messages mentioning a contingency appear on **28 days, 19 of them with one before 10:00**. These are rough regex counts. Expect low power for a text increment at G1; market notices and outage text have to carry more of the load.

**Status trap [U]:** messages show Active/Cancelled, and an original may be relabelled after the fact. Use `status` only from captures we made ourselves before the decision time.

## 3. Missing vintages: handling
1. Pull API-archive files for Dec 5, 2025 onward, using the archive's post time as `published_at`.
2. No archive file: leave it missing with a gap flag. Never substitute a later vintage or an actual.
3. `published_at` quality levels: `posted` (ERCOT list/archive), `page` (timestamp on the message), `fetched` (our fetch time). Wayback text counts as `page`, with source recorded.
4. Run the fundamentals and text variants on the same days; drop text-gap days from all variants in the ablation.

**Archiving started.** [snapshot.py](../data/raw_stage0/snapshot.py) is a one-shot byte copy (no parsing, no schedule): ops messages Jun–Nov, the seven-day forecast and SCED feeds, outages and corrections, with a SHA-256 manifest. Wayback captures are in `ops_wayback/`. Nothing recurring is installed; that needs your answer on where the job runs. Until then, rerun at least every 6 days (or rely on the API archive). June messages may drop out when December starts.

## 4. Market rules: corrections to the spec
| Spec assumption | Finding |
|---|---|
| 10:00 CPT bids | Confirmed: DAM bids and offers due by 1000 [P] |
| RT settlement | PTP pays mean of four 15-min (sink - source) RT SPP [P]. Matches spec |
| Offer cap $5,000 | Two caps under RTC+B: day-ahead $5,000, real-time **$2,000** offers. But system lambda is capped at VOLL, set to the day-ahead cap ($5,000) [S]. RT *prices* can still approach $5,000, and congestion can add to that at a point. Use $5,000+ for short-RT stress, not $2,000. Caps drop if the annual peaker-margin or emergency trigger is hit [P] |
| Fees | No per-MWh fee found for virtuals or PTPs [U]. But cleared DAM energy bids **and PTPs pay a pro-rata Day-Ahead Make-Whole Charge** [P]. The admin fee is charged on metered load, so not here [P]. QSE/service fees and RUC/capacity-short exposure on energy-only offers: [U] |
| NPRR1343: fee on "inefficient" PTP bids | Pending. TAC recommended approval 11/18/2026; Board next. PRS priority is 2028. Would penalise low bids far from clearing; add a config flag |
| PTP credit | bid price x MW (if > 0) + 90th percentile of hourly positive RT (source - sink) over 30 days x MW [P] |
| Virtual bid credit | Lesser of bid or 85th-percentile 30-day DA price, plus e1 x the excess; e1 is a 95th-percentile ratio [P] |
| Step bids | A PTP bid has one MW and one not-to-exceed price, min 1 MW [P]. Steps need separate bids; whether several per path-hour are accepted is [U]. Energy-only offers allow up to 10 pairs [P] |
| Virtual + PTP combinations | Cannot combine to net a PTP between electrically similar points [P]; add a check |

## 5. Issues to settle before they bite
1. **G2 "deflated Sharpe > 0" always passes**: DSR is a probability in [0, 1]. Proposal: DSR >= 0.95.
2. **Temperature 0.** Current Claude models reject non-default sampling settings (older ones too from API version 2026-10-21). Use structured output, a pinned model, the cache and stored raw responses; measure agreement on repeat runs. If you need literal temperature 0, choose a provider or local model that supports it.
3. **LLM leakage cannot be fully removed by prompt.** A model trained past an event may know it. Record the training cutoff, and report results split before/after it.
4. **Sample size.** Dec 5 to Nov 24 is 355 days. A 2–3 month lockbox leaves about 265–295; a four-month first training window leaves about five months of out-of-sample, with one summer in total. A pass at G1 needs a large effect. Choose the lockbox dates now.
5. **Decision time vs. compute time.** Strictly-before 10:00 gives 09:30 load and 09:55 wind/solar, leaving under five minutes. Propose data cut **09:40** (09:30 load, 08:55 wind/solar) and record committed by 09:50. Report 10:00 as a sensitivity.
6. **Fill rule.** `DA spread <= bid` treats the equality case as filled and ignores your own impact. Propose strict `<` in the base case.
7. **Placebo.** Shuffle text days within month/season, with many permutations, so it does not just break seasonality.
8. Predicting "RT above its hour-of-day 95th percentile" needs a trailing, as-of percentile, not a full-sample one.

## 6. Proposed architecture
```
adapters -> raw/ (bytes + manifest) -> normalise -> vintaged parquet -> as_of() -> features -> models -> paper bids
                                          DQ gate blocks here ^
```
- Python 3.12 (meets 3.11+), uv, `src/ercot_signal/`, pydantic-settings + YAML, DuckDB over parquet partitioned by source and publish month.
- **cron/systemd timer, not Prefect**: two jobs a day plus an hourly archiver.
- Tracking: append-only JSONL/DuckDB trial log with config hash and git SHA. No MLflow.
- **Own thin ERCOT client for raw data.** gridstatus (0.37.0, Python 3.11–3.14) parses to dataframes, which conflicts with archiving raw responses, and pulls ~18 dependencies. Use it only as a cross-check in tests.
- Append-only writes; the version is a counter per key ordered by `published_at`; fetch time stored separately, so a late backfill never looks like early knowledge.
- pytest, ruff, mypy, GitHub Actions. Heavy dependencies needing approval later: lightgbm, scikit-learn, sentence-transformers (pulls in torch).

## 7. LLM cost, rough
About 1,500 ops messages since go-live plus notices. Assuming ~1.5k input + ~0.7k output tokens (incl. thinking) per item: about $0.02 per item on Claude Opus 5.5 ($4/$20 per M), so ~$30 per 1,500-item pass, half with batch. Haiku 5.5 ($0.10/$0.50) is under $1. Boilerplate rules would cut it further. Outage report rows are structured and need no LLM. Excludes prompt-iteration passes.

## 8. Questions for you
1. **ERCOT API:** do you have an account (username, password, subscription key)? Put them in an untracked `.env`, not in chat. Any existing raw data? Any paid Grid Status plan?
2. **Job host:** laptop, VPS or cloud? Recommended: a small always-on VPS.
3. **LLM:** provider, env var name, and literal temperature 0 or not?
4. **Budget:** monthly cap. Suggested: $50 hard stop.
5. **Accept** the 09:40 cut, DSR >= 0.95, strict fill, within-season placebo?
6. **Lockbox:** suggest Sep 1 – Nov 24, 2026.
7. Is GitHub wanted (private repo), and may I run `git init` and install uv at Stage 1?
8. Any MIS Secure or QSE access? Assumed none.

## 9. Archive check results (API)
| Source | Files listed (from Dec 4) | Days short of expected count* | Days with no file in the hour before 09:40 |
|---|---|---|---|
| Load: NP3-565 / 560 / 561 | 8,537 / 8,542 / 8,542 | 3 / 2 / 2 | 0 |
| Wind: NP4-732 / 742 | 8,538 each | 6 | 0 |
| Solar: NP4-737 / 745 | 8,537 each | 7 | 0 |
| SCED shadow prices NP6-86 | 8,360 | 60, mostly May and Jul-Sep | 2 (Apr 11, May 22) |
| Outage capacity NP3-233 | 8,536 | 8 | not checked |
| RT SPP NP6-905 | 34,168 | 7 | not checked |
| DAM SPP NP4-190 / shadow NP4-191 | 356 each | 0 | n/a |
| Unplanned outages NP1-346 | 354 | 2 (Mar 9, Oct 6) | n/a |
| RT / DAM corrections | 276 / 9 | event-driven | n/a |

*Includes two artifacts: Mar 8 (DST, 23 h) and Nov 24 (partial day). Extra files on one day could mask a missing hour; counts are per day, not per hour. The same holds at a 10:00 cut.

- **Same files:** 21 archive downloads (3 per source, 7 sources) matched the snapshot byte-for-byte, with identical post times. All compared files date from Jul-Nov 2026, so "original" is inferred, not proven, for earlier months. Full downloads not yet done.
- **DST:** 23 and 25 hourly files, and 92 and 100 RT price files, on Mar 8 and Nov 1.
- **Trap:** archive `postDatetime` carries no UTC offset, so the repeated hour on Nov 1 (01:00-02:00) is ambiguous there. Resolve by document ID order, and test it. The file list does carry an offset.
- **Trap:** NP6-86 gaps may be hours with nothing binding or missing posts. Establish which before using bind frequency.
- **DAM late posts:** the latest was 16:11 CPT, still before the next day's cut.
- **RT corrections:** none listed after Sep 1, 2026. Not known whether none occurred.

Decisions taken: 09:40 cut (10:00 as sensitivity), VPS host, local git and uv with no GitHub, lockbox Sep 1 - Nov 24, 2026. The user said "use your defaults"; DSR >= 0.95, strict fill and within-season placebo were treated as included.

## Sources
[Nodal Protocols, June 2026](https://www.ercot.com/files/docs/2026/05/29/June-1-2026-Nodal-Protocols.pdf) · [NPRR1343](https://www.ercot.com/mktrules/issues/NPRR1343) · [NP1-346-ER](https://www.ercot.com/mp/data-products/data-product-details?id=NP1-346-ER) · [API archive depth](https://github.com/ercot/api-specs/discussions/24) · [API release notes](https://developer.ercot.com/applications/pubapi/relnotes/) · [16 TAC 25.509](https://www.law.cornell.edu/regulations/texas/16-Tex-Admin-Code-SS-25-509) · [RTC+B cap split](https://www.yesenergy.com/blog/ercot-rtcb-market-redesign-faq-part-ii) · [Grid Status cutoff recipe](https://docs.gridstatus.io/developers/guides/recipes/ercot-day-ahead-load-forecast-cutoff.md)
