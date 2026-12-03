"""The lockbox (config `lockbox`) may be read once. Opening it writes a record that cannot be undone.

Only code holding a `Token` may build features, targets or folds that reach the lockbox. A token is
issued once; a re-run after a crash is allowed only with the same code commit and configuration,
so nothing can be tuned after looking.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from . import log
from .config import Config
from .trials import _git_head

RECORD = "lockbox_opened.json"


class LockboxError(RuntimeError):
    """The lockbox was already opened with different code or configuration."""


@dataclass(frozen=True)
class Token:
    """Proof that the lockbox was opened through `open_once`."""

    opened_at: str
    code: str
    config_hash: str


# Configuration that shapes features, targets, models and gates. Collection settings (sources, HTTP,
# data-quality rules, paths on disk) are left out so archiver fixes do not change the hash.
MODEL_CONFIG = (
    "study_start",
    "lockbox",
    "decision",
    "text_gaps",
    "stage2",
    "scarcity",
    "benchmarks",
    "stage3",
    "stage4",
    "stage5",
    "stage5b",
    "final_test",
)


def config_hash(cfg: Config) -> str:
    """Hash of the modelling configuration."""
    blob = json.dumps(cfg.model_dump(mode="json", include=set(MODEL_CONFIG)), sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def record_path(cfg: Config) -> Path:
    """Where the opening is recorded."""
    return cfg.data_dir / RECORD


def open_once(cfg: Config, purpose: str, code: str | None = None) -> Token:
    """Open the lockbox, or re-open it for an identical re-run."""
    code = code or _git_head()
    if code.endswith("-dirty") or code == "unknown":
        raise LockboxError("commit all changes before opening the lockbox (code must be a clean commit)")
    h = config_hash(cfg)
    path = record_path(cfg)
    if path.exists():
        rec = json.loads(path.read_text())
        if rec["code"] != code or rec["config_hash"] != h:
            raise LockboxError(
                f"lockbox already opened at {rec['opened_at']} with code {rec['code']} "
                f"and config {rec['config_hash']}; refusing a different run"
            )
        log.info("lockbox_rerun", **rec)
        return Token(rec["opened_at"], code, h)
    rec = {
        "opened_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "code": code,
        "config_hash": h,
        "purpose": purpose,
        "lockbox": [str(cfg.lockbox.start), str(cfg.lockbox.end)],
    }
    path.write_text(json.dumps(rec, indent=1))
    log.info("lockbox_opened", **rec)
    return Token(rec["opened_at"], code, h)
