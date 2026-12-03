# Data improvements (after Stage 5b)

## Daily archiver now scheduled on this Mac

There are two LaunchAgents in `~/Library/LaunchAgents`, with templates in `deploy/macos/`:

| Job | When (Mac clock is Eastern; CPT = ET − 1 h all year) | Command |
|---|---|---|
| `com.ercotsignal.archive` | hourly at :02 ET, plus 10:32 ET (09:32 CPT, just before the cut) | `ercot-signal archive` |
| `com.ercotsignal.daily` | 10:41 ET (09:41 CPT) | `ercot-signal daily` (archive, then the data-quality gate) |

How the jobs run:
- **Wrapper:** both use `deploy/macos/run.sh`, which serialises runs with `lockf` and logs to `data/logs/launchd.log`.
- **Tested:** a run started by launchd itself exited 0.
- **Sleep and time zone:** a job missed during sleep runs once on wake. If the Mac's time zone changes, the times shift.
- **Commands:**
  - check: `launchctl list | grep ercotsignal`
  - remove: `launchctl bootout gui/$(id -u)/com.ercotsignal.archive` (and the same for `.daily`)

Limits:
- **Only while the Mac is on and awake.** The 7-day API feeds are caught up on the next run. Status changes in Operations Messages between runs are lost.
- **Text before Nov 28 stays as it is.** The about 33 days of missing Operations Messages can't be recovered.

## Market Notices: now collected (`notices.py`, source `market_notices`)

- **Bulk listing solved.** The archive page is a GET form (`/services/comm/mkt_notices/archives?category=&sd=&ed=&pageSize=100&page=`).
- **How each notice is stored:**
  - each notice page is fetched once and stored raw;
  - `published_at` is its "Sent:" time (CPT);
  - each revision (-01, -02, …) is its own item;
  - the category comes from the per-category listings (`none` if uncategorised).
- **Backfill:** Dec 1, 2025 – Nov 25, 2026 gave **486 notices**, none failed:
  - Outages (ERCOT IT systems) 108;
  - Operations 99;
  - General 59;
  - uncategorised 56;
  - Releases 54;
  - CRR 37;
  - other categories 73.
- **Grid content:** 294 notices mention transmission, outage, GTC, constraint, kV, congestion or contingency, by a rough regex. Examples are GTC limit updates such as Valley Export, and EAP proposals at named 345 kV substations.
- **Daily capture:** `archive` now captures notices from the last 10 days on every run.
- **Retries:** fetches back off on connection drops, 429 and 5xx. The Operations Messages page fetch now does the same.
- **Not yet used as features.** Any feature design must be decided on training months only.

## Transmission outages: not public; constraint forecasts added instead

- **Not public:** detailed transmission outages are kept in ERCOT's Outage Scheduler on the secure MIS. ERCOT's own change request (SCR774) describes the public outage-statistics reports as empty placeholders.
- **Added instead, raw only for now:** ERCOT's RUC studies of active and binding transmission constraints. They are the best public proxy for congestion ERCOT expects.
  - weekly RUC (NP5-753, 29 documents since Dec 3);
  - hourly RUC (NP5-755, 5,075 documents).
  - The daily RUC report (NP5-754) is left out because it is published after the 09:40 decision.

## Tests

`tests/test_notices.py` (3 tests) covers:
- list parsing;
- fields and the CPT-to-UTC Sent time in winter and summer;
- capture is point-in-time (a notice is invisible before its Sent time), labels uncategorised notices, and never fetches a page twice.

Whole suite: 115 pass; ruff and strict mypy are clean.

## Still open

- **New features:** notice and RUC-constraint features, designed on training months, then a re-test of the anchored design. The lockbox is still unused.
- **Gold set:** labels are still needed (`reports/gold_set_to_label.csv`).
- **VPS:** an always-on host would remove the sleep gaps.

## New features (built 2026-11-28; part A, in `data/derived/text_features.jsonl`)

There is one row per key and delivery day, built through `AsOf` at the decision time. The new code is in `gridfeat.py`, and RUC files now parse into the vintage store (`ruc` parser).

| Feature | Meaning | Available |
|---|---|---|
| `hruc_n`, `hruc_violation_mw` | constraints and total violation MW in the latest hourly RUC run before the decision (it covers the rest of D-1) | from 2026-05-01 |
| `hruc_zone_n` | of those, constraints with a station in the key's zones | from 2026-05-01 |
| `wruc_d_n`, `wruc_d_zone_n`, `wruc_d_violation_mw` | the same from the latest weekly RUC run, for the delivery day itself | from 2026-10-31 (lockbox only) |
| `ntc_gtc_14d`, `ntc_gtc_zone_14d` | GTC / generic-limit notices in the last 14 days (all, and zone-matched) | all study days |
| `ntc_cmp_14d`, `ntc_cmp_zone_14d` | constraint-management-plan / EAP / RAS / mitigation notices | all study days |
| `ntc_sced_issue_7d` | shift-factor, irresolvable-constraint or price-correction notices in the last 7 days | all study days |
| `ntc_effective_near_d` | GTC or CMP notices whose "days affected" falls 0–7 days before D | all study days |

How the features were built:
- **Latest run only.** Only the latest RUC run before the decision counts, so a constraint that a later run dropped never lingers.
- **Stations to zones.** A station gets a zone only if the price nodes named after it all lie in one zone. 1,005 nodes are zoned, from the training window.
- **Notice rules from training months only.** The notice classes were written from the Dec–Apr notices. The SCED-issue class was narrowed after a bare "SCED" match fired on 116 of 145 training days; it now fires on 21.
- **Sparse in training.** Over the 145 training days, GTC notices appear on 18 days, zone-matched CMP notices on 0 and notices taking effect near D on 27.

What can test them:
- **Hourly RUC:** starts May 1, so neither the Dec–Apr training window nor the Feb–Apr development months can test it. Only a model trained on May onward and tested on the lockbox can.
- **Weekly RUC:** exists only inside the lockbox.
- **Notices:** testable on any window.

Tests: `tests/test_gridfeat.py` (3 tests) covers station-zone matching (including ambiguous and unknown stations), use of the latest run only, items published at the decision time being invisible, notice classes and zones, the narrowed SCED rule, and effective dates. Whole suite: 118 pass.
