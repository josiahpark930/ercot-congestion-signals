# Stage 4: text features

## What was built

| Module | Purpose |
|---|---|
| `extract.py` | **Part A.** Each Operations Message is read on its own by Claude Haiku 5.5 and fills a fixed pydantic form: category, equipment type, voltage (kV), outage type, zone, relevance 0–3 for each frozen path with a one-line rationale, severity 0–10, novelty. The prompt is versioned (`ops-v1`). The cache key is a hash of text, message type, prompt version and model. Spending is checked before every call against a per-run cap ($10) and a per-month cap ($50), and logged to `data/llm_spend.jsonl`. There is no cross-item or event-level judgment. |
| `rules.py` | **Part A, free (the configured default, `stage4.extractor: rules`).** Fills the same form with keyword and pattern rules, written from training-window messages only (Dec–Apr). Covers: category and severity rules, cancellations as updates, ERCOT's OCN → Advisory → Watch → Emergency ladder, place names → zone, kV by pattern, and per-path relevance from category and zone. No API, no cost, identical output every run. Added category `congestion_action` for manual actions, unsolved contingencies, IROLs, RAS changes and pre-posturing. |
| `embed.py` | **Part B.** Local `all-MiniLM-L6-v2` sentence embeddings of each distinct message (732 through August). PCA is fitted per walk-forward fold on training items only. Each decision day gets the decay-weighted mean of the components of messages public before its decision time. |
| `textfeat.py` | Point-in-time aggregates per (path or hub, delivery day), all read through `AsOf.items`. See the feature list below. |
| `gold.py` | Writes the 100-item labelling sheet (training window only, stratified by message type) and scores cached extractions against your labels. It never calls the model. |

Feature list:
- **Outages (NP1-346):** MW out at the decision time, by fuel and in total.
- **New outages:** count and MW first seen since the previous decision. Each daily snapshot republishes every open outage, so this uses the first time an outage appeared.
- **Outages over time:** decay-weighted MW.
- **Zone-matched outages:** MW out and new MW in the zones the path is exposed to (`stage4.path_zones` in config).
- **Message counts:** all messages, new messages, ERCOT stress types (Watch, Advisory, Alert, Emergency Notice, OCN) and DC-tie curtailments.
- **LLM aggregates:** max severity of new messages, decayed severity, stress, transmission-outage and new-event counts, zone-matched counts, and decayed per-path relevance.
- **Text gaps:** windows that overlap a known Operations Message gap give NaN for message features (38 of 268 days through August).
- **Partial extraction:** if any message in a window has no cached extraction, the LLM features for that window are NaN.

Outage zones come from the training window only. Each price node is placed in the hub whose DA basis to HB_HUBAVG it correlates with best (at least 0.5). A resource gets that zone when its name prefixes exactly one placed zone. 447 of 620 outage resources are placed: West 149, North 93, Houston 85, South 77, Panhandle 43. FarWest and Coast can't be told apart this way.

New dependencies: `anthropic`, `sentence-transformers` (with PyTorch; `.venv` is now 1.0 GB). The model download was about 90 MB.

## Status

| Part | State |
|---|---|
| Outage and message-count features | Built through 2026-08-31 (`data/derived/text_features.jsonl`) |
| Embeddings | Built (732 messages) |
| Rule-based extraction | **In use.** Features built through August: 230 of 268 days (the rest are text gaps). Days with a zone-matched new event: HB_WEST→HB_NORTH 61, HB_SOUTH→HB_HOUSTON 32, HB_PAN→HB_NORTH 13. Unclassified ("other"): 4 of 373 training messages, 21 of 359 May–Aug messages. Zone unknown: 4 training, 44 May–Aug. I did not tune the rules on May–Aug wording. |
| LLM extraction | Not used, to avoid charges. The code stays, switchable with `stage4.extractor: llm` if you ever want to compare (about $0.15 for 732 messages). |
| Gold set | Sheet ready: `reports/gold_set_to_label.csv`, with a guide in `reports/gold_set_instructions.md`. Label from your own reading, not from the rules. Then `uv run ercot-signal gold-score` measures the rules. |

## Decisions and limits

- **No LLM on outages.** NP1-346 rows are already structured: resource, fuel, MW, start and end times. An LLM would only re-read those fields and guess locations it can't know, so outages use deterministic parsing plus the zone map. Part A covers the free-text Operations Messages, the only place transmission equipment and voltage appear.
- **No transmission outage feed.** Transmission outages are not collected. Market Notices are still not collected either.
- **Reproducibility.** Current Claude models take no temperature setting. Repeat runs are reproducible through the pinned model, the schema-constrained output and the cache. A first run is not guaranteed to match a later first run.
- **Not used yet:** Operations Message status (Active or Cancelled, `ops_status`).
- **No results yet.** Text features have not been scored. Stage 5 runs the ablation (fundamentals, +A, +B, +A+B) on the same folds.

## Tests

`tests/test_stage4.py` (14 tests), all with a fake LLM or the rules, so no spending. It covers:
- the schema rejects out-of-range or extra fields;
- the cache key covers text, type, prompt and model;
- the prompt is for a single item;
- cache hits make no call, and spend is logged;
- the run cap stops before overspending;
- the monthly cap counts earlier runs in the same month only;
- outage features: active, ended, published-at-the-decision-time and republished outages;
- message features: text gap, missing extraction, decay, zone matching;
- embedding day components ignore items that are not yet public;
- PCA refuses too few items;
- gold-set scoring;
- the rules: congestion action with zone, voltage and relevance; cancellations; routine, real and false emergencies; the Watch ladder; DC ties.

Whole suite: 102 pass; ruff and strict mypy are clean.
