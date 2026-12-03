import datetime as dt
from pathlib import Path

import yaml

from conftest import ROOT

REG = ROOT / Path("config/side_pjm_constraints.yaml")


def test_registration_periods_are_consistent_and_2025_stays_out_of_the_screen():
    r = yaml.safe_load(REG.read_text())
    f, s, c = r["fetch"], r["screen"], r["confirm"]
    assert r["registered"] == dt.date(2026, 11, 30) and r["universe"]["top_n"] == 20
    assert f["end"] < c["window"]["start"] and s["rows"]["end"] == f["end"]  # screen never sees 2025
    assert f["start"] <= r["universe"]["select_window"]["start"] - dt.timedelta(days=30)
    assert c["train"] == s["rows"] and c["retrain"] == "never"
    assert c["fetch"]["start"] <= c["window"]["start"] - dt.timedelta(days=30)
    assert r["baselines"]["recent"] == "rate_7d"
    assert r["features"]["load"]["areas"] == ["RTO", "MIDATL", "DOM", "WEST"]
    assert r["amendments"]["A1"]["before_data"] is True
    assert r["screen"]["bootstrap"] == {"reps": 2000, "block_days": 7, "seed": 11, "ci": 0.95}
