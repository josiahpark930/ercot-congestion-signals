"""Part A: per-item LLM extraction of ERCOT Operations Messages into a fixed schema.

Each item is read on its own (no cross-item or event-level judgment). Results are cached on disk by
(text hash, prompt version, model), so re-runs are free and reproducible: the current Claude models
take no temperature setting, so determinism comes from the pinned model, the schema-constrained
output and the cache. Spending is guarded per run and per calendar month before every call.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Callable, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from . import log
from .config import Llm

PROMPTS: dict[str, str] = {
    "ops-v1": """You read one ERCOT (Texas grid operator) Operations Message and fill a fixed form.
Judge only this message. Do not guess facts it does not state: use "unknown" or null instead.

Fields:
- category: what the message is mainly about.
- equipment_type: the grid equipment named, if any.
- voltage_kv: the voltage in kV if stated (for example 345 or 138), else null.
- outage_type: forced, planned or none if the message concerns an outage; unknown if unclear.
- zone: the area named or clearly implied by a named place (West = Permian/Midland/Odessa,
  FarWest = far west Texas/El Paso area served by ERCOT, Panhandle, North = Dallas-Fort Worth and
  north, Houston, South = San Antonio/Austin/south Texas, Coast); systemwide if it applies to the whole
  ERCOT system; unknown if no area is given.
- path_relevance: for each listed path, 0 (none), 1 (weak), 2 (moderate) or 3 (strong) relevance of
  this message to real-time congestion on that path, with a one-sentence rationale.
- severity: 0 (routine, informational) to 10 (emergency load shed), for real-time grid stress.
- novelty: new (a new event), update (an update or cancellation of an earlier event) or routine
  (a recurring report such as a daily notice).

Paths (spread = sink minus source): {paths}

Message type: {msg_type}
Message: {text}""",
}


class Category(StrEnum):
    """Main subject of a message."""

    transmission_outage = "transmission_outage"
    congestion_action = "congestion_action"
    generation_outage = "generation_outage"
    emergency = "emergency"
    conservation_appeal = "conservation_appeal"
    weather = "weather"
    dc_tie = "dc_tie"
    ancillary_deployment = "ancillary_deployment"
    capacity_or_reserves = "capacity_or_reserves"
    market_or_systems = "market_or_systems"
    routine_report = "routine_report"
    other = "other"


class Equipment(StrEnum):
    """Equipment named in a message."""

    line = "line"
    transformer = "transformer"
    autotransformer = "autotransformer"
    breaker = "breaker"
    substation = "substation"
    generator = "generator"
    dc_tie = "dc_tie"
    none = "none"
    other = "other"


class OutageType(StrEnum):
    """Kind of outage."""

    forced = "forced"
    planned = "planned"
    none = "none"
    unknown = "unknown"


class Zone(StrEnum):
    """Area of the grid."""

    West = "West"
    FarWest = "FarWest"
    Panhandle = "Panhandle"
    North = "North"
    Houston = "Houston"
    South = "South"
    Coast = "Coast"
    systemwide = "systemwide"
    unknown = "unknown"


class Novelty(StrEnum):
    """Whether the message reports something new."""

    new = "new"
    update = "update"
    routine = "routine"


class PathRelevance(BaseModel):
    """Relevance of one message to one path."""

    model_config = ConfigDict(extra="forbid")
    path: str
    relevance: int = Field(ge=0, le=3)
    rationale: str


class Extraction(BaseModel):
    """The fixed form filled for each message."""

    model_config = ConfigDict(extra="forbid")
    category: Category
    equipment_type: Equipment
    voltage_kv: int | None
    outage_type: OutageType
    zone: Zone
    path_relevance: list[PathRelevance]
    severity: int = Field(ge=0, le=10)
    novelty: Novelty


class BudgetExceeded(RuntimeError):
    """A call would exceed the run or monthly spending cap."""


def cache_key(text: str, msg_type: str, prompt_version: str, model: str) -> str:
    """Hash of everything that determines an extraction."""
    blob = json.dumps([text, msg_type, prompt_version, model], ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def prompt(version: str, text: str, msg_type: str, paths: Sequence[str]) -> str:
    """Render a versioned prompt."""
    return PROMPTS[version].format(paths=", ".join(paths), msg_type=msg_type or "unknown", text=text)


# A caller sends (model, prompt, max_tokens) and gets (Extraction, input_tokens, output_tokens).
Caller = Callable[[str, str, int], tuple[Extraction, int, int]]


def anthropic_caller(api_key: str) -> Caller:
    """Real caller: Claude via the Anthropic SDK with schema-constrained output."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key, max_retries=4)

    def call(model: str, text: str, max_tokens: int) -> tuple[Extraction, int, int]:
        r = client.messages.parse(
            model=model,
            max_tokens=max_tokens,
            thinking={"type": "disabled"},
            messages=[{"role": "user", "content": text}],
            output_format=Extraction,
        )
        if r.stop_reason == "refusal" or r.parsed_output is None:
            raise RuntimeError(f"no extraction (stop_reason={r.stop_reason}, request={r._request_id})")
        return r.parsed_output, r.usage.input_tokens, r.usage.output_tokens

    return call


class Extractor:
    """Cached, budget-guarded extraction."""

    def __init__(
        self,
        data_dir: Path,
        cfg: Llm,
        caller: Caller,
        paths: Sequence[str],
        now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    ) -> None:
        self.cfg, self.caller, self.paths, self.now = cfg, caller, list(paths), now
        self.cache_dir = data_dir / "llm_cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.spend_log = data_dir / "llm_spend.jsonl"
        self.run_spend = 0.0

    def _cost(self, tin: int, tout: int) -> float:
        return tin / 1e6 * self.cfg.price_in_per_mtok + tout / 1e6 * self.cfg.price_out_per_mtok

    def month_spend(self) -> float:
        """USD spent this calendar month (UTC), from the spend log."""
        if not self.spend_log.exists():
            return 0.0
        month = f"{self.now():%Y-%m}"
        total = 0.0
        for line in self.spend_log.read_text().splitlines():
            e = json.loads(line)
            if e["at"].startswith(month):
                total += e["usd"]
        return total

    def _guard(self, worst: float) -> None:
        if self.run_spend + worst > self.cfg.run_cap_usd:
            raise BudgetExceeded(f"run cap ${self.cfg.run_cap_usd} reached (spent ${self.run_spend:.4f})")
        if self.month_spend() + worst > self.cfg.monthly_cap_usd:
            raise BudgetExceeded(f"monthly cap ${self.cfg.monthly_cap_usd} reached")

    def get(self, text: str, msg_type: str) -> tuple[Extraction, bool]:
        """Extraction for one item and whether it came from the cache."""
        key = cache_key(text, msg_type, self.cfg.prompt_version, self.cfg.model)
        path = self.cache_dir / f"{key}.json"
        if path.exists():
            return Extraction.model_validate_json(json.loads(path.read_text())["extraction"]), True
        p = prompt(self.cfg.prompt_version, text, msg_type, self.paths)
        # Worst case before calling: prompt at ~1 token per 3 characters plus a full output.
        self._guard(self._cost(len(p) // 3 + 50, self.cfg.max_tokens))
        ext, tin, tout = self.caller(self.cfg.model, p, self.cfg.max_tokens)
        usd = self._cost(tin, tout)
        self.run_spend += usd
        with self.spend_log.open("a") as f:
            f.write(
                json.dumps(
                    {
                        "at": self.now().isoformat(),
                        "key": key,
                        "in": tin,
                        "out": tout,
                        "usd": usd,
                        "model": self.cfg.model,
                    }
                )
                + "\n"
            )
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "key": key,
                    "model": self.cfg.model,
                    "prompt_version": self.cfg.prompt_version,
                    "text": text,
                    "msg_type": msg_type,
                    "extraction": ext.model_dump_json(),
                }
            )
        )
        tmp.replace(path)
        return ext, False

    def run(self, items: Sequence[dict[str, Any]]) -> dict[str, int | float]:
        """Extract every item; stops cleanly at a cap and reports progress."""
        done = cached = 0
        try:
            for it in items:
                _, hit = self.get(it["text"], it["msg_type"])
                done += 1
                cached += hit
        except BudgetExceeded as e:
            log.error("llm_budget_stop", reason=str(e), done=done)
        return {"items": len(items), "done": done, "from_cache": cached, "run_usd": round(self.run_spend, 4)}


def cached(data_dir: Path, cfg: Llm, text: str, msg_type: str) -> Extraction | None:
    """Look up an extraction without ever calling the model."""
    path = data_dir / "llm_cache" / f"{cache_key(text, msg_type, cfg.prompt_version, cfg.model)}.json"
    if not path.exists():
        return None
    return Extraction.model_validate_json(json.loads(path.read_text())["extraction"])
