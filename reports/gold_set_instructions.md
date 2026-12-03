# Gold-set labelling guide

Fill one row per message in `gold_set_to_label.csv`, judging **only that message**. Please label
from your own reading, without looking at `src/ercot_signal/rules.py` or any extractor output, so
the gold set stays independent. Leave nothing blank except `voltage_kv` (blank = not stated) and
`notes`. `congestion_action` = ERCOT manual actions, unsolved contingencies, IROLs, RAS changes,
pre-posturing and Transmission Watches.

- **category**: one of `transmission_outage`, `congestion_action`, `generation_outage`, `emergency`, `conservation_appeal`, `weather`, `dc_tie`, `ancillary_deployment`, `capacity_or_reserves`, `market_or_systems`, `routine_report`, `other`
- **equipment_type**: one of `line`, `transformer`, `autotransformer`, `breaker`, `substation`, `generator`, `dc_tie`, `none`, `other`
- **outage_type**: one of `forced`, `planned`, `none`, `unknown`
- **zone**: one of `West`, `FarWest`, `Panhandle`, `North`, `Houston`, `South`, `Coast`, `systemwide`, `unknown`
- **novelty**: one of `new`, `update`, `routine`
- **voltage_kv**: number if stated (345, 138, ...), else blank
- **severity**: 0 (routine) to 10 (emergency load shed), for real-time grid stress
- **relevance <path>**: 0 none, 1 weak, 2 moderate, 3 strong, for real-time congestion on that path

Paths: HB_WEST->HB_NORTH, HB_SOUTH->HB_HOUSTON, HB_PAN->HB_NORTH, LZ_WEST->HB_WEST, ELMCRK_RN->HB_NORTH

Zones: West = Permian/Midland/Odessa; FarWest = far west Texas; Panhandle; North = DFW and north;
Houston; South = San Antonio/Austin/south Texas; Coast; systemwide = whole ERCOT;
unknown = not stated.
