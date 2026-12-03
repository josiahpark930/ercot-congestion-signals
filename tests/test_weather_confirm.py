import datetime as dt
import json
import random

import pytest

from ercot_signal import events, final
from ercot_signal import weather_confirm as wc

TAUS_N = 7


def write_look(cfg, look, passed):
    p = final.scores_path(cfg, look)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"stamp": {}, "g1_prime": {"pass": passed}}))


def test_registration_is_valid_and_outside_protected_windows(cfg):
    reg, h = wc.load_registration()
    assert reg["variants"] == ["fundamentals", "plus_weather", "placebo_weather"] and len(h) == 16
    events.check_window(cfg, reg["train"]["start"], reg["train"]["end"])
    events.check_window(cfg, reg["test"]["start"], reg["test"]["end"])
    assert reg["test"]["start"] > cfg.final_test.looks[-1].test_end
    assert "weather_confirm.py" not in {p.name for p in final.model_modules()}


def test_refuses_before_its_date_and_before_the_final_test_concludes(cfg):
    reg, _ = wc.load_registration()
    with pytest.raises(wc.NotYet, match="2027-06-02"):
        wc.check_ready(cfg, reg, dt.date(2027, 6, 1))
    with pytest.raises(wc.NotYet, match="not concluded"):
        wc.check_ready(cfg, reg, dt.date(2027, 6, 2))  # no look has run
    write_look(cfg, "interim", passed=False)
    with pytest.raises(wc.NotYet, match="not concluded"):
        wc.check_ready(cfg, reg, dt.date(2027, 6, 2))  # failed interim: March look still to come
    write_look(cfg, "final", passed=False)
    wc.check_ready(cfg, reg, dt.date(2027, 6, 2))
    final.scores_path(cfg, "final").unlink()
    write_look(cfg, "interim", passed=True)
    assert wc.final_test_concluded(cfg)  # passing interim: no final look


def test_lockbox_is_refused_even_after_the_final_test(cfg):
    with pytest.raises(ValueError, match="protected"):
        events.check_window(cfg, dt.date(2026, 11, 20), dt.date(2026, 12, 1), after_final_test=True)
    events.check_window(cfg, dt.date(2027, 2, 20), dt.date(2027, 3, 31), after_final_test=True)
    with pytest.raises(ValueError, match="protected"):
        events.check_window(cfg, dt.date(2027, 2, 20), dt.date(2027, 3, 31))


def preds_with(cfg, shift):
    """Core-path predictions where plus_weather is `shift` closer to y than fundamentals."""
    rng = random.Random(0)
    out = []
    for path in cfg.stage5.g1.core_paths:
        for i in range(90):
            d = dt.date(2027, 3, 1) + dt.timedelta(days=i)
            for _ in range(4):
                y = rng.gauss(0, 5)
                fund = [y + 3 + q for q in range(-3, 4)]
                plus = [y + 3 - shift + q for q in range(-3, 4)]
                out.append(
                    {
                        "key": path,
                        "delivery_date": d,
                        "y": y,
                        "fundamentals": fund,
                        "plus_weather": plus,
                        "placebo_weather": fund,
                    }
                )
    return out


def test_pooled_gate(cfg):
    good = wc.gate(cfg, preds_with(cfg, 1.0))
    assert good["pass"] and good["pooled_plus"]["skill"] > 0 and good["pooled_plus"]["days"] == 90
    assert len(good["pooled_plus"]["paths"]) == 4
    assert not wc.gate(cfg, preds_with(cfg, 0.0))["pass"]
