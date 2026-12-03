"""Append-only trial log: every configuration evaluated is recorded, kept or not."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any


def _git_head() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
        dirty = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, check=True)
        return out.stdout.strip() + ("-dirty" if dirty.stdout.strip() else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def record(log_path: Path, kind: str, params: dict[str, Any], results: dict[str, Any]) -> str:
    """Append one trial and return its id (hash of kind and params)."""
    blob = json.dumps({"kind": kind, "params": params}, sort_keys=True, default=str)
    trial_id = hashlib.sha256(blob.encode()).hexdigest()[:16]
    entry = {
        "trial_id": trial_id,
        "kind": kind,
        "at": dt.datetime.now(dt.UTC).isoformat(),
        "code": _git_head(),
        "params": params,
        "results": results,
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as f:
        f.write(json.dumps(entry, sort_keys=True, default=str) + "\n")
    return trial_id
