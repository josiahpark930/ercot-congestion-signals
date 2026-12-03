import datetime as dt
import json

import duckdb
import pytest

from conftest import utc
from ercot_signal import features, final, lockbox, targets, walkforward
from ercot_signal.asof import AsOf

DEC = [dt.date(2026, 12, 4), dt.date(2026, 12, 5)]


def fake_git(monkeypatch, dirty=""):
    """Pretend the modelling files are committed (or `dirty`) at commit abc."""

    def git(*args):
        if args[0] == "status":
            return dirty
        if args[0] == "ls-files":
            return "\n".join(args[args.index("--") + 1 :])
        return "abc"

    monkeypatch.setattr(final, "_git", git)


def test_lockbox_window_is_central_midnight_to_midnight(cfg):
    w = cfg.lockbox.window()
    assert w.start == utc(2026, 9, 1, 5)  # CDT
    assert w.end == utc(2026, 11, 25, 6)  # CST after Nov 1


def test_dev_folds_are_after_the_lockbox_and_trained_before_it(cfg):
    f = walkforward.dev_fold(cfg, "final")
    assert (f.start, f.end, f.train_end) == (dt.date(2026, 12, 4), dt.date(2027, 2, 28), dt.date(2026, 8, 31))
    assert f.train_cutoff == cfg.lockbox.window().start  # targets public before the lockbox began
    i = walkforward.dev_fold(cfg, "interim")
    assert (i.start, i.end) == (f.start, dt.date(2027, 1, 15))
    assert (i.train_end, i.train_cutoff) == (f.train_end, f.train_cutoff)  # same training rows


def test_looks_registration_rules(cfg):
    ft, lb = cfg.final_test, cfg.lockbox
    a, b = ft.looks
    assert (a.name, a.gate_ci, a.earliest_run) == ("interim", 0.99, dt.date(2027, 1, 17))
    assert (b.name, b.gate_ci, b.earliest_run) == ("final", 0.95, dt.date(2027, 3, 2))

    def with_looks(*looks):
        return ft.model_copy(update={"looks": list(looks)})

    with pytest.raises(ValueError, match="interim, then final"):
        with_looks(b, a).check(lb)
    with pytest.raises(ValueError, match="as strict"):
        with_looks(a.model_copy(update={"gate_ci": 0.9}), b).check(lb)
    with pytest.raises(ValueError, match="last test day"):
        with_looks(a.model_copy(update={"earliest_run": a.test_end}), b).check(lb)
    with pytest.raises(ValueError, match="grow"):
        with_looks(a.model_copy(update={"test_end": b.test_end}), b).check(lb)


def test_dev_days_never_touch_the_lockbox(cfg):
    lb = cfg.lockbox
    train, test = final.dev_days(cfg, "final")
    donors = final.text_days(cfg, "final")
    assert train[-1] == dt.date(2026, 8, 31) and (test[0], test[-1]) == (
        dt.date(2026, 12, 4),
        dt.date(2027, 2, 28),
    )
    assert not any(lb.start <= d <= lb.end for d in train + test + donors)
    assert dt.date(2026, 11, 25) in donors and dt.date(2026, 11, 25) not in test


def test_feature_days_after_the_lockbox_need_it_excluded(cfg):
    lb = cfg.lockbox
    with pytest.raises(ValueError, match="lockbox"):
        features.check_days(cfg, DEC, None, None)  # not excluded
    features.check_days(cfg, DEC, None, lb)  # excluded: allowed
    with pytest.raises(ValueError, match="lockbox"):
        features.check_days(cfg, [dt.date(2026, 11, 24), *DEC], None, lb)  # a lockbox day itself
    other = lb.model_copy(update={"end": dt.date(2026, 11, 1)})
    with pytest.raises(ValueError, match="lockbox"):
        features.check_days(cfg, DEC, None, other)  # only the exact lockbox counts


def test_hourly_view_drops_lockbox_days(cfg):
    path = cfg.data_dir / targets.HOURLY_FILE
    path.parent.mkdir(parents=True)
    days = ["2026-08-31", "2026-09-01", "2026-11-24", "2026-11-25", "2026-12-04"]
    con = duckdb.connect()
    con.execute(
        "COPY (SELECT CAST(d AS DATE) AS delivery_date, 1.0 AS rt_first FROM (SELECT unnest(?) AS d)) "
        f"TO '{path}' (FORMAT parquet)",
        [days],
    )
    targets.hourly_view(con, cfg.data_dir, (cfg.lockbox.start, cfg.lockbox.end))
    got = [str(r[0]) for r in con.execute("SELECT delivery_date FROM hourly ORDER BY 1").fetchall()]
    assert got == ["2026-08-31", "2026-11-25", "2026-12-04"]
    targets.hourly_view(con, cfg.data_dir)
    assert con.execute("SELECT count(*) FROM hourly").fetchone() == (5,)


def test_asof_blackout_hides_lockbox_publications(cfg):
    d = cfg.data_dir / "items/source=market_notices/month=2026-11"
    d.mkdir(parents=True)
    con = duckdb.connect()
    con.execute(
        f"""COPY (SELECT * FROM (VALUES
              ('a', TIMESTAMPTZ '2026-11-20 12:00:00+00', 1, 'in the lockbox'),
              ('b', TIMESTAMPTZ '2026-11-25 05:59:00+00', 1, 'last lockbox minute (CST)'),
              ('c', TIMESTAMPTZ '2026-11-26 12:00:00+00', 1, 'after')) t(item_id, published_at, version, text))
            TO '{d}/x.parquet' (FORMAT parquet)"""
    )
    t = utc(2026, 12, 3, 15, 40)
    assert [r["item_id"] for r in AsOf(cfg.data_dir, t).items("market_notices")] == ["a", "b", "c"]
    hidden = AsOf(cfg.data_dir, t, blackout=cfg.lockbox.window()).items("market_notices")
    assert [r["item_id"] for r in hidden] == ["c"]


def test_registration_matches_config(cfg):
    final.check_registration(cfg)
    bad = cfg.model_copy(update={"stage5": cfg.stage5.model_copy(update={"augmented": "plus_a"})})
    with pytest.raises(final.FinalTestError, match="plus_ab"):
        final.check_registration(bad)
    llm = cfg.model_copy(update={"stage4": cfg.stage4.model_copy(update={"extractor": "llm"})})
    with pytest.raises(final.FinalTestError, match="rule-based"):
        final.check_registration(llm)


def test_each_look_refuses_before_its_date(cfg, monkeypatch):
    fake_git(monkeypatch)
    with pytest.raises(final.FinalTestError, match="2027-01-17"):
        final.run_dev(cfg, "interim", today=dt.date(2027, 1, 16))
    with pytest.raises(final.FinalTestError, match="2027-03-02"):
        final.run_dev(cfg, "final", today=dt.date(2027, 3, 1))
    assert not any(final.scores_path(cfg, lk).exists() for lk in final.LOOKS)


def write_look(cfg, look, st, passed):
    path = final.scores_path(cfg, look)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"stamp": st, "g1_prime": {"pass": passed}}))


def test_look_order(cfg, monkeypatch):
    fake_git(monkeypatch)
    st = final.stamp(cfg)
    final.check_order(cfg, "final", st)  # interim skipped: allowed
    write_look(cfg, "interim", st, passed=False)
    final.check_order(cfg, "final", st)  # failed interim: same code goes on
    with pytest.raises(final.FinalTestError, match="no tuning"):
        final.check_order(cfg, "final", {**st, "model_code": "def"})  # changed after the interim look
    write_look(cfg, "interim", st, passed=True)
    with pytest.raises(final.FinalTestError, match="interim look passed"):
        final.check_order(cfg, "final", st)
    write_look(cfg, "final", st, passed=False)
    with pytest.raises(final.FinalTestError, match="after the final"):
        final.check_order(cfg, "interim", st)


def test_gate_uses_the_look_interval_but_never_widens_the_placebo():
    from conftest import ROOT
    from ercot_signal import ablation
    from ercot_signal.config import load_config

    c = load_config(ROOT / "config/base.yaml")

    def vs(ci, gate):
        return {"ci": ci, "ci_gate": gate}

    r = {
        "plus_ab": {
            "vs_market_dist": vs([0.01, 0.1], [-0.01, 0.1]),
            "vs_fundamentals": vs([0.01, 0.1], [0.005, 0.1]),
        },
        "placebo_ab": {"vs_fundamentals": vs([0.001, 0.1], [-0.01, 0.1])},
    }
    s = {"dart": {p: r for p in c.stage5.g1.core_paths}}
    g95 = ablation.gate_g1_prime(c, s)
    assert g95["counts"] == {"beats_market_dist": 4, "text_gain": 4, "placebo_gain_vanishes": 0}
    g99 = ablation.gate_g1_prime(c, s, 0.99)
    # wider interval: market_dist no longer beaten; placebo judged at 95%, so it still does not vanish
    assert g99["counts"] == {"beats_market_dist": 0, "text_gain": 4, "placebo_gain_vanishes": 0}
    assert g99["gate_ci"] == 0.99 and not g99["pass"]


def test_runs_need_a_clean_commit_and_cannot_change_after_looking(cfg, monkeypatch):
    fake_git(monkeypatch, dirty=" M src/ercot_signal/models.py")
    with pytest.raises(final.FinalTestError, match="clean commit"):
        final.stamp(cfg)
    fake_git(monkeypatch)
    st = final.stamp(cfg)
    write_look(cfg, "final", st, passed=False)
    path = final.scores_path(cfg, "final")
    final._once(path, st)  # identical re-run allowed
    with pytest.raises(final.FinalTestError, match="no tuning"):
        final._once(path, {**st, "model_code": "def"})
    tweaked = cfg.model_copy(update={"stage3": cfg.stage3.model_copy(update={"seed": 1})})
    with pytest.raises(final.FinalTestError, match="different code or configuration"):
        final.dev_passed(tweaked, final.stamp(tweaked))


def test_lockbox_stays_closed_unless_dev_passed(cfg, monkeypatch):
    fake_git(monkeypatch)
    with pytest.raises(final.FinalTestError, match="final-dev"):
        final.run_lockbox(cfg)  # no development check yet
    write_look(cfg, "interim", final.stamp(cfg), passed=False)
    write_look(cfg, "final", final.stamp(cfg), passed=False)
    with pytest.raises(final.FinalTestError, match="stays closed"):
        final.run_lockbox(cfg)  # both looks failed
    write_look(cfg, "interim", {"model_code": "old", "config_hash": "x"}, passed=True)
    with pytest.raises(final.FinalTestError, match="different code"):
        final.run_lockbox(cfg)  # a pass from other code does not count
    assert not lockbox.record_path(cfg).exists()


def test_part_a_check_names_missing_inputs(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text(json.dumps({"out_mw_total": 1, "ops_n": 2, "ntc_gtc_14d": 0, "hruc_n": 0}) + "\n")
    with pytest.raises(final.FinalTestError, match="ruc_weekly"):
        final.check_part_a(f)


def test_stamp_covers_modelling_code_and_config_only(cfg, monkeypatch):
    names = {p.name for p in final.model_modules()}
    assert {"final.py", "ablation.py", "features.py", "models.py", "asof.py", "config.py"} <= names
    assert not names & {"cli.py", "client.py", "pipeline.py", "normalise.py", "notices.py", "briefing.py"}
    fake_git(monkeypatch)
    st = final.stamp(cfg)
    other_commit = {**st, "commit": "def"}
    assert final.same(st, other_commit)  # a new commit alone changes nothing
    http = cfg.model_copy(update={"http": cfg.http.model_copy(update={"timeout_s": 99})})
    assert final.stamp(http)["config_hash"] == st["config_hash"]  # collection settings
    seed = cfg.model_copy(update={"stage3": cfg.stage3.model_copy(update={"seed": 1})})
    assert final.stamp(seed)["config_hash"] != st["config_hash"]  # modelling settings


def test_every_config_section_is_classified():
    from ercot_signal.config import Config

    collection = {
        "data_dir",
        "listing_start",
        "http",
        "max_plausible_lift_hours",
        "ops_pages",
        "sources",
        "dq",
        "trial_log",
    }
    assert set(Config.model_fields) == collection | set(lockbox.MODEL_CONFIG)
