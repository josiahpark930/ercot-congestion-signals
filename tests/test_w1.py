import datetime as dt
import email.utils

import httpx
import numpy as np
import pytest

from conftest import utc
from ercot_signal import final, gefs, w1

REG, _ = w1.load_registration()
D = dt.date(2026, 3, 15)
T = utc(2026, 3, 14, 14, 40)  # decision for D: 09:40 CDT on D-1


def http_with(posted: dict[str, dt.datetime]) -> httpx.Client:
    """Fake S3: HEAD on a run's last index returns its posting time; runs not listed are missing."""

    def handler(req: httpx.Request) -> httpx.Response:
        run = req.url.path.split("/")[2]
        if req.method == "HEAD" and run in posted:
            return httpx.Response(200, headers={"last-modified": email.utils.format_datetime(posted[run])})
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_run_must_be_posted_before_the_decision():
    assert gefs.choose_run(http_with({"06": utc(2026, 3, 14, 9, 47)}), REG, D, T)[1] == "06"
    late06 = {"06": T, "00": utc(2026, 3, 14, 3, 50)}  # 06z posted at t: not usable
    assert gefs.choose_run(http_with(late06), REG, D, T)[1:] == ("00", utc(2026, 3, 14, 3, 50))
    with pytest.raises(gefs.NotPosted):
        gefs.choose_run(http_with({"06": T + dt.timedelta(hours=1)}), REG, D, T)


def test_index_ranges_including_the_last_message():
    idx = "1:0:d=x:TMP:2 m above ground:30 hour fcst:\n2:100:d=x:UGRD:10 m above ground:30 hour fcst:\n"
    got = gefs._ranges(
        idx, [{"name": "TMP", "level": "2 m above ground"}, {"name": "UGRD", "level": "10 m above ground"}]
    )
    assert got == {"TMP": (0, 99), "UGRD": (100, None)}
    with pytest.raises(KeyError):
        gefs._ranges(idx, [{"name": "DSWRF", "level": "surface"}])


def test_url_and_box():
    assert gefs._url("B", "pgrb2ap5", dt.date(2026, 3, 14), "06", "gespr", 24) == (
        "B/gefs.20260314/06/atmos/pgrb2ap5/gespr.t06z.pgrb2a.0p50.f024"
    )
    lats, lons = gefs.box_coords()
    assert (len(lats), len(lons)) == (23, 28)  # matches a real decoded Texas box
    assert all(m.any() for m in w1.zone_masks(REG).values())


def fake_day(run="06"):
    shape = (23, 28)
    arrays = {}
    for file in ("geavg", "gespr"):
        for lead in gefs.LEADS[run]:
            for name in ("TMP", "UGRD", "VGRD", "TCDC", "DSWRF"):
                base = {"TMP": 293.15, "UGRD": 3.0, "VGRD": 4.0, "TCDC": 50.0, "DSWRF": 400.0}[name]
                arrays[f"{file}:{name}:{lead}"] = np.full(
                    shape, base if file == "geavg" else lead / 10, np.float32
                )
    return {"meta": {"run_day": str(D - dt.timedelta(days=1)), "run": run, "posted_at": ""}, "arrays": arrays}


def test_features_map_each_hour_to_the_nearest_lead(tmp_path):
    rows = w1.day_rows(REG, D, fake_day())
    assert len(rows) == 24
    first, last = rows[0], rows[-1]
    assert first["w1_wind_speed_West"] == pytest.approx(5.0)  # hypot(3, 4)
    assert first["w1_temp_North"] == pytest.approx(20.0)
    # HE1 is 00-01 CDT = 05-06 UTC on D: nearest lead of D-1 06z is f024 (06 UTC) -> spread 2.4
    assert first["w1_temp_spread_North"] == pytest.approx(2.4)
    assert last["w1_temp_spread_North"] == pytest.approx(4.5)  # HE24: f045 and f048 tie; earlier wins
    assert first["w1_wind_spread_West"] == pytest.approx(np.hypot(2.4, 2.4))
    assert first["w1_temp_spread_North_day"] == pytest.approx(3.6)  # mean of leads 24..48
    p = tmp_path / "d.npz"
    gefs.save(p, fake_day())
    back = gefs.load_day(p)
    assert back["meta"]["run"] == "06" and len(back["arrays"]) == 2 * 9 * 5


def test_fetch_never_touches_protected_windows(cfg):
    with pytest.raises(ValueError, match="protected"):
        gefs.fetch(cfg, REG, dt.date(2026, 8, 25), dt.date(2026, 9, 5))
    with pytest.raises(ValueError, match="protected"):
        gefs.fetch(cfg, REG, dt.date(2027, 1, 1), dt.date(2027, 1, 2))


def test_clean_removes_stored_days_and_derived_files(cfg):
    day = cfg.data_dir / gefs.OUT_DIR / "2026-03-15.npz"
    gefs.save(day, fake_day())
    feats = cfg.data_dir / w1.FEATURES
    feats.parent.mkdir(parents=True, exist_ok=True)
    feats.write_text("x")
    assert set(w1.clean(cfg, yes=False)) == {feats, day.parent}
    w1.clean(cfg, yes=True)
    assert not day.parent.exists() and not feats.exists()


def test_w1_is_outside_the_final_test_stamp():
    names = {p.name for p in final.model_modules()}
    assert not names & {"w1.py", "gefs.py", "sidescreen.py"}
