"""Command line entry points."""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import sys
from pathlib import Path

import httpx

from . import dq, features, log, pipeline, selection, targets, walkforward
from .asof import AsOf
from .catalog import Catalog
from .client import ErcotClient
from .config import Config, Secrets, load_config
from .timeutil import CPT, UTC, decision_time


def alert(secrets: Secrets, message: str) -> None:
    """Log an error and POST it if a webhook is configured."""
    log.error("ALERT", message=message)
    url = secrets.alert_webhook_url.get_secret_value()
    if url:
        try:
            httpx.post(url, json={"text": f"ercot-signal: {message}"}, timeout=15).raise_for_status()
        except httpx.HTTPError as e:
            log.error("alert_delivery_failed", reason=type(e).__name__)


def archive(cfg: Config, secrets: Secrets, cat: Catalog) -> None:
    """Archive everything new."""
    now = dt.datetime.now(UTC)
    # Text first: it is the only data with no second source. Its failure must not stop the rest.
    ops_error: Exception | None = None
    try:
        log.info("ops", messages=pipeline.capture_ops(cat, cfg, now))
    except Exception as e:
        ops_error = e
        alert(secrets, f"ops capture failed: {type(e).__name__}: {e}")
    try:
        from . import notices

        local = now.astimezone(CPT).date()
        log.info("notices", **notices.capture(cat, local - dt.timedelta(days=10), local, now))
    except Exception as e:
        ops_error = ops_error or e
        alert(secrets, f"market notice capture failed: {type(e).__name__}: {e}")
    client = ErcotClient(secrets, cfg.http)
    pipeline.sync_listings(cat, client, cfg, now)
    pipeline.fetch(cat, client, cfg)
    log.info("rows", **pipeline.normalise(cat, cfg))
    if ops_error is not None:
        raise ops_error


def check(cfg: Config, delivery: dt.date) -> list[dq.Finding]:
    """Run the gate for a delivery date at its configured decision time."""
    t = decision_time(delivery, cfg.decision.time, cfg.decision.lead_days)
    found = dq.gate(AsOf(cfg.data_dir, t, cfg.text_gaps), cfg, delivery)
    log.info("dq_pass", delivery=delivery, warnings=dq.as_dicts(found))
    return found


def select_paths(cfg: Config, *, force: bool) -> None:
    """Run selection, write the report, freeze the list and log the trial."""
    sel, _ = selection.run(cfg)
    out = Path("reports/stage2_path_selection.md")
    out.parent.mkdir(exist_ok=True)
    out.write_text(selection.report(sel, cfg))
    frozen = selection.freeze(cfg, sel, force=force)
    trial = selection.log_trial(cfg, sel)
    log.info(
        "paths_selected",
        core=sel.core,
        resource_node=sel.resource_node,
        report=str(out),
        frozen=str(frozen),
        trial=trial,
        forced=force,
    )


def run_walkforward(cfg: Config) -> None:
    """Fit all folds, score, log the trial and write the report."""
    scores = walkforward.run(cfg)
    walkforward.write(cfg.data_dir / "derived/stage3_scores.json", scores)
    trial = walkforward.log_trial(cfg, scores)
    out = Path("reports/stage3_walkforward.md")
    out.write_text(walkforward.report(cfg, scores, trial))
    log.info("walkforward_done", report=str(out), trial=trial)


def stage4(cfg: Config, secrets: Secrets, args: argparse.Namespace) -> None:
    """Stage 4 commands."""
    from . import embed, extract, gold, textfeat

    paths = [p.name for p in selection.load_frozen(cfg)]
    end = cfg.stage3.evaluation_end
    if args.cmd == "extract":
        key = secrets.anthropic_api_key.get_secret_value()
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set in .env")
        ex = extract.Extractor(cfg.data_dir, cfg.stage4.llm, extract.anthropic_caller(key), paths)
        log.info(
            "extracted",
            **ex.run(textfeat.ops_items_for_extraction(cfg, end)),
            month_usd=round(ex.month_spend(), 4),
        )
    elif args.cmd == "embed":
        embed.embed_items(
            cfg.data_dir, cfg.stage4.embedding.model, textfeat.ops_items_for_extraction(cfg, end)
        )
    elif args.cmd == "gold-sample":
        out = Path("reports/gold_set_to_label.csv")
        n = gold.sample(cfg, paths, out)
        Path("reports/gold_set_instructions.md").write_text(gold.instructions(paths))
        log.info("gold_sampled", items=n, sheet=str(out))
    elif args.cmd == "gold-score":
        print(json.dumps(gold.score(cfg, args.csv, paths), indent=1))
    else:
        textfeat.build_zone_map(cfg)
        textfeat.build(cfg, features.keys_for(selection.load_frozen(cfg), cfg.scarcity.hubs))


def run_ablation(cfg: Config) -> None:
    """Stage 5: fit all variants, score, apply G1, log the trial, write the report."""
    from . import ablation

    scores = ablation.run(cfg)
    (cfg.data_dir / "derived/stage5_scores.json").write_text(ablation.dumps(scores))
    trial = ablation.log_trial(cfg, scores)
    out = Path("reports/stage5_ablation.md")
    out.write_text(ablation.report(cfg, scores, trial))
    log.info("ablation_done", report=str(out), trial=trial, g1=scores["g1"])


def run_stage5b(cfg: Config) -> None:
    """Market-anchored ablation on the development months (the lockbox opens only via the final test)."""
    from . import ablation

    s5b = cfg.stage5b
    scores = ablation.run(cfg, months=s5b.dev_months, end=cfg.stage2.train.end, anchored=True)
    scores["g1_prime"] = ablation.gate_g1_prime(cfg, scores)
    (cfg.data_dir / "derived/stage5b_dev_scores.json").write_text(ablation.dumps(scores))
    trial = ablation.log_trial(cfg, scores, "stage5b_dev")
    Path("reports/stage5b_dev.md").write_text(ablation.report_5b(cfg, scores, trial, "development (Feb-Apr)"))
    log.info("stage5b_dev_done", trial=trial, g1_prime=scores["g1_prime"])


def write_briefing(cfg: Config, secrets: Secrets, delivery: dt.date) -> None:
    """Rebuild prices and write the briefing; a failure alerts but never fails the daily job."""
    from . import briefing

    try:
        targets.build_hourly(cfg.data_dir, cfg.study_start, delivery)
        briefing.build(cfg, delivery)
    except Exception as e:  # the archive and gate already succeeded
        log.info("briefing_failed", error=f"{type(e).__name__}: {e}")
        alert(secrets, f"briefing failed: {type(e).__name__}: {e}")


def main(argv: list[str] | None = None) -> int:
    """Run a command; non-zero exit and an alert on failure."""
    ap = argparse.ArgumentParser(prog="ercot-signal")
    ap.add_argument("--config", type=Path, default=Path("config/base.yaml"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("archive", help="capture text, list, download and normalise new data")
    sub.add_parser("normalise", help="normalise already downloaded documents")
    imp = sub.add_parser("import-stage0")
    imp.add_argument("path", type=Path)
    rb = sub.add_parser("rebuild", help="regenerate one normalised source from raw")
    rb.add_argument("source")
    c = sub.add_parser("check", help="data-quality gate")
    c.add_argument("--delivery", type=dt.date.fromisoformat)
    bt = sub.add_parser("build-targets", help="rebuild the hourly price table used for targets")
    bt.add_argument("--end", type=dt.date.fromisoformat)
    sp = sub.add_parser("select-paths", help="Stage 2 path selection on the training window")
    sp.add_argument("--force", action="store_true", help="replace a frozen path list")
    sub.add_parser("build-features", help="Stage 3 point-in-time features through evaluation_end")
    sub.add_parser("walkforward", help="Stage 3 walk-forward evaluation and report")
    sub.add_parser("extract", help="Stage 4 Part A: LLM extraction of Operations Messages (spends money)")
    sub.add_parser("embed", help="Stage 4 Part B: local embeddings of Operations Messages")
    sub.add_parser("gold-sample", help="write the gold-set labelling sheet")
    gs = sub.add_parser("gold-score", help="score cached extractions against the labelled gold set")
    gs.add_argument("csv", type=Path, nargs="?", default=Path("reports/gold_set_to_label.csv"))
    sub.add_parser("build-text-features", help="Stage 4 point-in-time text features")
    nb = sub.add_parser("notices", help="list and fetch Market Notices for a date range")
    nb.add_argument("--start", type=dt.date.fromisoformat, required=True)
    nb.add_argument("--end", type=dt.date.fromisoformat, required=True)
    sub.add_parser("ablation", help="Stage 5 text ablation, statistics, placebo and gate G1")
    sub.add_parser("stage5b-dev", help="Stage 5b: market-anchored ablation on the development months")
    fd = sub.add_parser("final-dev", help="final test step 1: one look at the development check")
    fd.add_argument("--look", choices=["interim", "final"], required=True)
    fl = sub.add_parser("final-lockbox", help="final test step 2: open the lockbox ONCE if step 1 passed")
    fl.add_argument("--yes-open-the-lockbox", action="store_true", required=True)
    sub.add_parser("constraint-screen", help="side project 3: constraint-binding screen, once")
    sub.add_parser(
        "constraint-confirm", help="side project 3: confirmation on Mar-May 2027 (from 2027-06-02)"
    )
    sub.add_parser(
        "weather-confirm", help="side project 2: pooled W0+W1 test on Mar-May 2027 (from 2027-06-02)"
    )
    sub.add_parser("pjm-check", help="side project 4: confirm PJM feed field names from metadata (no data)")
    sub.add_parser("pjm-screen", help="side project 4: build rows and run the registered PJM screen once")
    pf = sub.add_parser("pjm-fetch", help="side project 4: download the registered PJM screen window")
    pf.add_argument("--feeds", nargs="+", choices=["rt", "da", "load"], default=["rt", "da", "load"])
    pf.add_argument("--confirm", action="store_true", help="the confirmation window (only after a pass)")
    sub.add_parser("pjm-confirm", help="side project 4: the registered 2025 confirmation, once, after a pass")
    sub.add_parser("w1-fetch", help="side project 2 W1: download GEFS Texas boxes for the screen window")
    sub.add_parser("w1-screen", help="side project 2 W1: build features and run the registered screen once")
    sub.add_parser("w0-screen", help="side project 2 W0: build features and run the registered screen once")
    sc = sub.add_parser("side-clean", help="list (with --yes: delete) a dropped side project's derived files")
    sc.add_argument("project", choices=["w0", "w1", "weather-confirm", "constraints", "pjm"])
    sc.add_argument("--yes", action="store_true", help="actually delete them")
    sub.add_parser("event-screen", help="side project 1: run the pre-registered event-study screen once")
    br = sub.add_parser("briefing", help="write tomorrow's briefing (benchmarks and new publications)")
    br.add_argument("--delivery", type=dt.date.fromisoformat)
    d = sub.add_parser("daily", help="archive, gate tomorrow, write tomorrow's briefing")
    d.add_argument("--delivery", type=dt.date.fromisoformat)
    args = ap.parse_args(argv)
    log.setup()
    cfg = load_config(args.config)
    secrets = Secrets()  # type: ignore[call-arg]  # filled from the environment
    cat = Catalog(cfg.data_dir)
    with (cfg.data_dir / "lock").open("w") as lock:
        try:
            if args.cmd != "check":
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            tomorrow = dt.datetime.now(CPT).date() + dt.timedelta(days=1)
            if args.cmd == "archive":
                archive(cfg, secrets, cat)
            elif args.cmd == "normalise":
                log.info("rows", **pipeline.normalise(cat, cfg))
            elif args.cmd == "rebuild":
                pipeline.rebuild(cat, cfg, args.source, dt.datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
                log.info("rows", **pipeline.normalise(cat, cfg))
            elif args.cmd == "import-stage0":
                log.info("imported", messages=pipeline.import_stage0(cat, args.path, cfg.ops_pages))
            elif args.cmd == "check":
                check(cfg, args.delivery or tomorrow)
            elif args.cmd == "build-targets":
                targets.build_hourly(cfg.data_dir, cfg.study_start, args.end or dt.datetime.now(CPT).date())
            elif args.cmd == "build-features":
                features.build(cfg, features.keys_for(selection.load_frozen(cfg), cfg.scarcity.hubs))
            elif args.cmd == "walkforward":
                run_walkforward(cfg)
            elif args.cmd in ("extract", "embed", "gold-sample", "gold-score", "build-text-features"):
                stage4(cfg, secrets, args)
            elif args.cmd == "notices":
                from . import notices

                now = dt.datetime.now(UTC)
                log.info("notices", **notices.capture(cat, args.start, args.end, now))
            elif args.cmd == "ablation":
                run_ablation(cfg)
            elif args.cmd == "stage5b-dev":
                run_stage5b(cfg)
            elif args.cmd == "final-dev":
                from . import final

                final.run_dev(cfg, args.look)
            elif args.cmd == "final-lockbox":
                from . import final

                final.run_lockbox(cfg)
            elif args.cmd == "select-paths":
                select_paths(cfg, force=args.force)
            elif args.cmd == "w0-screen":
                from . import w0

                w0.run_screen(cfg)
            elif args.cmd == "constraint-confirm":
                from . import constraints

                print(json.dumps(constraints.run_confirm(cfg)["gate"], default=str))
            elif args.cmd == "constraint-screen":
                from . import constraints

                print(json.dumps(constraints.run_screen(cfg)["gate"], default=str))
            elif args.cmd == "weather-confirm":
                from . import weather_confirm

                print(json.dumps(weather_confirm.run(cfg)["gate"], default=str))
            elif args.cmd == "pjm-check":
                from . import pjm

                res = pjm.check(cfg, pjm.api_from(secrets))
                print(json.dumps({"pass": res["pass"], **{k: v["missing"] for k, v in res["feeds"].items()}}))
            elif args.cmd == "pjm-screen":
                from . import pjm_screen

                print(json.dumps(pjm_screen.run_screen(cfg)["gate"]))
            elif args.cmd == "pjm-fetch":
                from . import pjm

                window = pjm.load_registration()["confirm"]["fetch"] if args.confirm else {}
                print(
                    json.dumps(
                        pjm.fetch(
                            cfg,
                            pjm.api_from(secrets),
                            window.get("start"),
                            window.get("end"),
                            feeds=tuple(args.feeds),
                        )
                    )
                )
            elif args.cmd == "pjm-confirm":
                from . import pjm_screen

                print(json.dumps(pjm_screen.run_confirm(cfg)["gate"]))
            elif args.cmd in ("w1-fetch", "w1-screen"):
                from . import w1

                print(json.dumps(w1.fetch(cfg) if args.cmd == "w1-fetch" else w1.run_screen(cfg)["gate"]))
            elif args.cmd == "side-clean":
                from . import constraints, pjm, w0, w1, weather_confirm

                mod = {
                    "w0": w0,
                    "w1": w1,
                    "weather-confirm": weather_confirm,
                    "constraints": constraints,
                    "pjm": pjm,
                }[args.project]
                files = mod.clean(cfg, yes=args.yes)
                print(json.dumps({"deleted" if args.yes else "would_delete": [str(f) for f in files]}))
            elif args.cmd == "event-screen":
                from . import events

                events.run_screen(cfg)
            elif args.cmd == "briefing":
                from . import briefing

                briefing.build(cfg, args.delivery or tomorrow)
            else:
                archive(cfg, secrets, cat)
                warnings = check(cfg, args.delivery or tomorrow)
                write_briefing(cfg, secrets, args.delivery or tomorrow)
                print(json.dumps({"status": "ok", "warnings": dq.as_dicts(warnings)}))
        except Exception as e:
            alert(secrets, f"{args.cmd} failed: {type(e).__name__}: {e}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
