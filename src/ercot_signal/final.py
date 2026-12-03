"""The pre-registered final test (config `final_test`, registered 2026-11-28).

1. Development check (`run_dev`), in two pre-registered looks (interim, then final): one
   market-anchored model per variant, trained once on delivery days through `dev.train_end` with
   targets public before the lockbox began, and tested without retraining on
   `dev.test_start`..`look.test_end`. No lockbox day is used in any form: lockbox
   delivery days are removed from every price read (targets, price lags, benchmark and climatology
   history, scarcity-percentile history) and everything published during the lockbox is hidden from
   features. Gate G1' decides, with the look's interval width for the two "beats" conditions.
   A passing interim look ends the development check; a failing one leaves everything as it was
   for the final look.
2. Lockbox (`run_lockbox`): only if the development check passed, with the same modelling code and
   configuration, the lockbox is opened once and the expanding monthly walk-forward runs on
   `lockbox_months`. G1' there is the final verdict.

Each step runs once: a re-run is allowed only with identical modelling code and configuration, so
nothing can be tuned after any look. The stamp covers `final.py`, every package module it imports,
`config/paths.yaml` and the modelling sections of the config (`lockbox.MODEL_CONFIG`); collection and
reporting code may change between looks.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from . import ablation, embed, features, lockbox, log, selection, targets, textfeat, walkforward
from .config import Config, DateSpan
from .db import connect
from .timeutil import CPT, hours_of_day

LOOKS = ("interim", "final")
LOCKBOX_FEATURES = "derived/final_features_lockbox.jsonl"
LOCKBOX_TEXT = "derived/final_text_features_lockbox.jsonl"
LOCKBOX_SCORES = "derived/final_lockbox_scores.json"
LOCKBOX_REPORT = Path("reports/final_lockbox.md")

# Each registered Part A input and the text-feature prefix that carries it.
PART_A_PREFIX = {
    "outages": "out_",
    "ops_messages_rules": "ops_",
    "market_notices": "ntc_",
    "ruc_hourly": "hruc_",
    "ruc_weekly": "wruc_",
}


class FinalTestError(RuntimeError):
    """The final test cannot run as registered."""


def features_file(look: str) -> str:
    """Feature file of a look."""
    return f"derived/final_features_{look}.jsonl"


def text_file(look: str) -> str:
    """Text-feature file of a look."""
    return f"derived/final_text_features_{look}.jsonl"


def scores_path(cfg: Config, look: str) -> Path:
    """Scores file of a look (its existence means the look ran)."""
    return cfg.data_dir / f"derived/final_{look}_scores.json"


def report_path(look: str) -> Path:
    """Report of a look."""
    return Path(f"reports/final_{look}.md")


def check_registration(cfg: Config) -> None:
    """The configuration still matches what was registered."""
    ft = cfg.final_test
    ft.check(cfg.lockbox)
    if ft.model != "anchored" or list(ft.variants) != list(cfg.stage5.variants):
        raise FinalTestError("variants or model differ from the registration")
    if cfg.stage5.augmented != "plus_ab":
        raise FinalTestError("the judged variant must be plus_ab")
    if cfg.stage4.extractor != "rules":
        raise FinalTestError("Part A was registered with the rule-based extractor")
    if set(ft.part_a) != set(PART_A_PREFIX) or ft.part_b != "embeddings":
        raise FinalTestError(f"unknown Part A/B inputs: {ft.part_a}, {ft.part_b}")
    if ft.lockbox_months != cfg.stage5b.lockbox_months:
        raise FinalTestError("lockbox months differ between final_test and stage5b")
    if not ft.open_lockbox_only_if_dev_passes:
        raise FinalTestError("the registration opens the lockbox only after a passing development check")


def dev_days(cfg: Config, look: str) -> tuple[list[dt.date], list[dt.date]]:
    """(training days, test days) of a look; neither touches the lockbox."""
    ft = cfg.final_test
    train = DateSpan(start=cfg.stage3.first_feature_day, end=ft.dev.train_end).days()
    test = DateSpan(start=ft.dev.test_start, end=ft.look(look).test_end).days()
    return train, test


def text_days(cfg: Config, look: str) -> list[dt.date]:
    """Training and test days, plus the post-lockbox days before the test (placebo donors only)."""
    train, test = dev_days(cfg, look)
    gap = DateSpan(start=cfg.lockbox.end + dt.timedelta(days=1), end=test[0] - dt.timedelta(days=1)).days()
    return train + gap + test


def check_date(cfg: Config, look: str, today: dt.date) -> None:
    """Refuse before the look's registered earliest run date."""
    first = cfg.final_test.look(look).earliest_run
    if today < first:
        raise FinalTestError(f"the {look} look may not run before {first} (today is {today})")


def check_order(cfg: Config, look: str, st: dict[str, str]) -> None:
    """Looks run in order, the final only after a failed interim, all with the same code and config."""
    if look == "interim" and scores_path(cfg, "final").exists():
        raise FinalTestError("the interim look may not run after the final look")
    if look == "final" and scores_path(cfg, "interim").exists():
        s = json.loads(scores_path(cfg, "interim").read_text())
        if not same(s["stamp"], st):
            raise FinalTestError("the interim look ran with different code or configuration (no tuning)")
        if s["g1_prime"]["pass"]:
            raise FinalTestError("the interim look passed; the final look is not run (open the lockbox)")


def check_prices(cfg: Config, last: dt.date) -> None:
    """Refuse until every hour of the last test day has complete prices on every path."""
    con = connect()
    targets.hourly_view(con, cfg.data_dir, (cfg.lockbox.start, cfg.lockbox.end))
    targets.register_paths(con, selection.load_frozen(cfg))
    got = con.execute(
        "SELECT path, count(*) FILTER (WHERE complete) FROM path_hours WHERE delivery_date = ? GROUP BY path",
        [last],
    ).fetchall()
    need = len(hours_of_day(last))
    short = [p.name for p in selection.load_frozen(cfg) if dict(got).get(p.name, 0) < need]
    if short:
        raise FinalTestError(f"prices for {last} are incomplete for {short}; rebuild targets")


PACKAGE = Path(__file__).parent
ROOT_ENTRY = "final"
EXTRA_FILES = ("config/paths.yaml",)  # the frozen path list the test reads


def model_modules(entry: str = ROOT_ENTRY) -> list[Path]:
    """Source files the final test runs: `final.py` and everything it imports from the package.

    Collection code (client, pipeline, normalise, notices, dq, cli) is outside it, so archiver fixes
    between looks do not invalidate the test; every change is still in git history.
    """
    seen: set[str] = set()
    todo = [entry]
    while todo:
        m = todo.pop()
        if m in seen or not (PACKAGE / f"{m}.py").exists():
            continue
        seen.add(m)
        text = (PACKAGE / f"{m}.py").read_text()
        for a, b in re.findall(r"^\s*from \. import ([\w, ]+)|^\s*from \.(\w+) import", text, re.M):
            todo += [x.strip() for x in a.split(",")] if a else [b]
    return [PACKAGE / f"{m}.py" for m in sorted(seen)]


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()


def stamp(cfg: Config) -> dict[str, str]:
    """Hashes of the modelling code and modelling configuration, plus the commit they came from.

    The modelling files must be committed and unchanged; other files may differ.
    """
    files = [*model_modules(), *(Path(f) for f in EXTRA_FILES)]
    try:
        dirty = _git("status", "--porcelain", "--", *map(str, files))
        tracked = set(_git("ls-files", "--full-name", "--", *map(str, files)).splitlines())
        commit = _git("rev-parse", "HEAD")
    except (OSError, subprocess.CalledProcessError) as e:
        raise FinalTestError("the final test must run from the git repository") from e
    if dirty or len(tracked) != len(files):
        raise FinalTestError("commit the modelling code before the final test (it must be a clean commit)")
    h = hashlib.sha256()
    root = PACKAGE.parent.parent
    for f in files:
        path = f if f.is_absolute() else root / f
        h.update(str(path.relative_to(root)).encode() + b"\0" + path.read_bytes())
    return {"model_code": h.hexdigest()[:16], "config_hash": lockbox.config_hash(cfg), "commit": commit}


def same(a: dict[str, str], b: dict[str, str]) -> bool:
    """Two runs used the same modelling code and configuration (the commit may differ)."""
    return a.get("model_code") == b.get("model_code") and a.get("config_hash") == b.get("config_hash")


def _once(path: Path, st: dict[str, str]) -> None:
    """Allow a step to run again only with identical modelling code and configuration."""
    if path.exists():
        prev = json.loads(path.read_text())["stamp"]
        if not same(prev, st):
            raise FinalTestError(
                f"{path.name} already exists from model code {prev.get('model_code')} and config "
                f"{prev.get('config_hash')}; refusing a different run (no tuning after looking)"
            )


def check_part_a(text_file: Path) -> None:
    """Every registered Part A input produced features."""
    first = json.loads(text_file.open().readline())
    missing = [k for k, pre in PART_A_PREFIX.items() if not any(n.startswith(pre) for n in first)]
    if missing:
        raise FinalTestError(f"text features lack registered Part A inputs: {missing}")


def run_dev(cfg: Config, look: str, today: dt.date | None = None) -> dict[str, Any]:
    """Step 1: one look at the development check."""
    check_registration(cfg)
    ft, lb = cfg.final_test, cfg.lockbox
    lk = ft.look(look)
    today = today or dt.datetime.now(CPT).date()
    check_date(cfg, look, today)
    st = stamp(cfg)
    check_order(cfg, look, st)
    _once(scores_path(cfg, look), st)
    targets.build_hourly(cfg.data_dir, cfg.study_start, today)
    check_prices(cfg, lk.test_end)
    keys = features.keys_for(selection.load_frozen(cfg), cfg.scarcity.hubs)
    train, test = dev_days(cfg, look)
    features.build(cfg, keys, days=train + test, exclude=lb, out_file=features_file(look))
    textfeat.build(cfg, keys, days=text_days(cfg, look), exclude=lb, out_file=text_file(look))
    check_part_a(cfg.data_dir / text_file(look))
    embed.embed_items(
        cfg.data_dir, cfg.stage4.embedding.model, textfeat.ops_items_for_extraction(cfg, lk.test_end, lb)
    )
    scores = ablation.run(
        cfg,
        end=lk.test_end,
        anchored=True,
        features_file=features_file(look),
        text_file=text_file(look),
        fold_list=[walkforward.dev_fold(cfg, look)],
        exclude=lb,
        gate_ci=lk.gate_ci,
    )
    scores["g1_prime"] = ablation.gate_g1_prime(cfg, scores, lk.gate_ci)
    scores["stamp"] = st
    scores["look"] = lk.model_dump(mode="json")
    scores["registration"] = ft.model_dump(mode="json")
    scores_path(cfg, look).write_text(ablation.dumps(scores))
    trial = ablation.log_trial(cfg, scores, f"final_dev_{look}")
    window = (
        f"final test, {look} look ({ft.dev.test_start} to {lk.test_end}, trained once to "
        f"{ft.dev.train_end}, gate at {lk.gate_ci:.0%})"
    )
    report_path(look).write_text(ablation.report_5b(cfg, scores, trial, window))
    log.info("final_dev_done", look=look, trial=trial, g1_prime=scores["g1_prime"])
    return scores


def dev_passed(cfg: Config, st: dict[str, str]) -> bool:
    """Whether a development look ran with this code and configuration and passed G1'."""
    ran = [lk for lk in LOOKS if scores_path(cfg, lk).exists()]
    if not ran:
        raise FinalTestError("run the development check (final-dev) before the lockbox")
    passed = False
    for lk in ran:
        s = json.loads(scores_path(cfg, lk).read_text())
        if not same(s["stamp"], st):
            raise FinalTestError(f"the {lk} look ran with different code or configuration")
        passed = passed or bool(s["g1_prime"]["pass"])
    return passed


def run_lockbox(cfg: Config) -> dict[str, Any]:
    """Step 2: open the lockbox once, only after a passing development check."""
    check_registration(cfg)
    st = stamp(cfg)
    if not dev_passed(cfg, st):
        raise FinalTestError("G1' did not pass on the development check; the lockbox stays closed")
    token = lockbox.open_once(cfg, "final test: G1' on the lockbox", code=st["model_code"])
    end = cfg.lockbox.end
    keys = features.keys_for(selection.load_frozen(cfg), cfg.scarcity.hubs)
    features.build(cfg, keys, end, token=token, out_file=LOCKBOX_FEATURES)
    textfeat.build(cfg, keys, end, token=token, out_file=LOCKBOX_TEXT)
    check_part_a(cfg.data_dir / LOCKBOX_TEXT)
    embed.embed_items(cfg.data_dir, cfg.stage4.embedding.model, textfeat.ops_items_for_extraction(cfg, end))
    scores = ablation.run(
        cfg,
        months=cfg.final_test.lockbox_months,
        end=end,
        anchored=True,
        token=token,
        features_file=LOCKBOX_FEATURES,
        text_file=LOCKBOX_TEXT,
    )
    scores["g1_prime"] = ablation.gate_g1_prime(cfg, scores)
    scores["stamp"] = st
    scores["lockbox"] = token.__dict__
    (cfg.data_dir / LOCKBOX_SCORES).write_text(ablation.dumps(scores))
    trial = ablation.log_trial(cfg, scores, "final_lockbox")
    LOCKBOX_REPORT.write_text(
        ablation.report_5b(cfg, scores, trial, f"LOCKBOX ({cfg.lockbox.start} to {end}), opened once")
    )
    log.info("final_lockbox_done", trial=trial, g1_prime=scores["g1_prime"])
    return scores
