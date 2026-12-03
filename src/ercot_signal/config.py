"""Configuration: YAML for behaviour, environment/.env for secrets."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Strict(BaseModel):
    """Base that rejects unknown keys, so config typos fail loudly."""

    model_config = ConfigDict(extra="forbid")


class Span(Strict):
    """Half-open UTC span."""

    start: AwareDatetime
    end: AwareDatetime


class DateSpan(Strict):
    """Inclusive date span."""

    start: dt.date
    end: dt.date

    def window(self) -> Span:
        """The span's delivery days as a half-open UTC window, midnight to midnight Central time."""
        cpt = ZoneInfo("America/Chicago")
        a = dt.datetime.combine(self.start, dt.time(), cpt)
        b = dt.datetime.combine(self.end + dt.timedelta(days=1), dt.time(), cpt)
        return Span(start=a.astimezone(dt.UTC), end=b.astimezone(dt.UTC))

    def days(self) -> list[dt.date]:
        """Every day in the span."""
        return [self.start + dt.timedelta(days=i) for i in range((self.end - self.start).days + 1)]


class Decision(Strict):
    """When the decision is taken, in Central Prevailing Time."""

    time: str
    deadline: str
    lead_days: int = 1


class Http(Strict):
    """Client politeness and retry settings."""

    min_interval_s: float
    max_retries: int
    timeout_s: float
    bulk_docs: int


class Source(Strict):
    """One ERCOT product and how to normalise it."""

    emil_id: str
    parser: str
    target: str | None = None
    name_regex: str | None = None


class DqRule(Strict):
    """Data-quality expectation for one source/series."""

    source: str
    series: str
    locations: list[str] = []
    window: Literal["delivery_day", "prior_day", "two_days_prior", "none"]
    interval_min: int = 60
    max_age_min: int
    max_missing: int = 0
    min: float
    max: float
    severity: Literal["block", "warn"] = "block"


class PathSpec(Strict):
    """A PTP path; spread = sink - source."""

    source: str
    sink: str

    @property
    def name(self) -> str:
        """Stable identifier, e.g. HB_WEST->HB_NORTH."""
        return f"{self.source}->{self.sink}"


class ResourceNodes(Strict):
    """How resource-node candidates are found on the training window."""

    sink: str
    west_reference: PathSpec
    min_west_corr: float
    shortlist: int


class Stage2(Strict):
    """Path selection settings."""

    train: DateSpan
    mvp_path: PathSpec
    candidates: list[PathSpec]
    resource_nodes: ResourceNodes
    large_move_usd: float
    min_large_move_days: int
    min_coverage: float
    min_constraint_link: float
    cluster_corr: float
    max_core_paths: int
    frozen_paths_file: Path


class Scarcity(Strict):
    """Scarcity target definitions."""

    hubs: list[str]
    thresholds_usd: list[float]
    percentile: float
    percentile_window_days: int


class Benchmarks(Strict):
    """Benchmark forecast settings."""

    quantiles: list[float]
    climatology_min_days: int
    fallback_window_days: int


class Lgbm(Strict):
    """LightGBM settings (fixed, not tuned on test folds)."""

    n_estimators: int
    learning_rate: float
    num_leaves: int
    min_child_samples: int
    subsample: float
    subsample_freq: int
    colsample_bytree: float
    reg_lambda: float


class Qrf(Strict):
    """Quantile random forest reference settings."""

    n_estimators: int
    min_samples_leaf: int
    max_features: float


class Stage3(Strict):
    """Fundamentals model and walk-forward settings."""

    first_feature_day: dt.date
    evaluation_end: dt.date
    test_months: list[str]
    purge_days: int
    revision_hours: int
    sced_lookback_hours: int
    tail_usd: float
    holidays: list[dt.date]
    seed: int
    lgbm: Lgbm
    qrf: Qrf
    ridge_alpha: float
    scarcity_monotone: dict[str, int]


class Llm(Strict):
    """LLM extraction settings and spending caps."""

    model: str
    prompt_version: str
    max_tokens: int
    price_in_per_mtok: float
    price_out_per_mtok: float
    run_cap_usd: float
    monthly_cap_usd: float


class Embedding(Strict):
    """Local sentence-embedding settings."""

    model: str
    pca_components: int


class Gold(Strict):
    """Gold-set sampling."""

    n: int
    seed: int


class Stage4(Strict):
    """Text feature settings."""

    extractor: Literal["rules", "llm"]
    llm: Llm
    embedding: Embedding
    lookback_hours: float
    decay_hours: float
    gold: Gold
    path_zones: dict[str, list[str]]


class Bootstrap(Strict):
    """Circular day-block bootstrap settings."""

    reps: int
    block_days: int
    seed: int
    ci: float


class Placebo(Strict):
    """Within-month text placebo."""

    min_shift_days: int
    seed: int


class Gate1(Strict):
    """Gate G1 thresholds, fixed before results."""

    core_paths: list[str]
    min_paths: int


class Stage5(Strict):
    """Ablation settings."""

    variants: list[Literal["fundamentals", "plus_a", "plus_b", "plus_ab"]]
    augmented: Literal["plus_a", "plus_b", "plus_ab"]
    bootstrap: Bootstrap
    dm_lag_days: int
    placebo: Placebo
    permutation_seed: int
    g1: Gate1


class Stage5b(Strict):
    """Market-anchored rethink."""

    lgbm: Lgbm
    dev_months: list[str]
    lockbox_months: list[str]
    open_lockbox_only_if_dev_passes: bool


class FinalDev(Strict):
    """Development check of the final test: one training window, one test start."""

    train_end: dt.date
    test_start: dt.date


class Look(Strict):
    """One pre-registered look at the development check."""

    name: Literal["interim", "final"]
    test_end: dt.date
    earliest_run: dt.date
    gate_ci: float


class FinalTest(Strict):
    """Pre-registered final test (see config comments for the procedure)."""

    registered: dt.date
    amended: dt.date
    model: Literal["anchored"]
    variants: list[Literal["fundamentals", "plus_a", "plus_b", "plus_ab"]]
    part_a: list[str]
    part_b: str
    dev: FinalDev
    looks: list[Look]
    lockbox_months: list[str]
    open_lockbox_only_if_dev_passes: bool

    def look(self, name: str) -> Look:
        """The look with this name."""
        for lk in self.looks:
            if lk.name == name:
                return lk
        raise ValueError(f"no registered look {name!r}")

    def check(self, lockbox: DateSpan) -> None:
        """Refuse a registration that would let the development check touch the lockbox."""
        if self.dev.train_end >= lockbox.start:
            raise ValueError("development training would include lockbox days")
        if self.dev.test_start <= lockbox.end + dt.timedelta(days=9):
            raise ValueError("development test days must start more than 9 days after the lockbox")
        if [lk.name for lk in self.looks] != ["interim", "final"]:
            raise ValueError("looks must be exactly interim, then final")
        a, b = self.looks
        if not (self.dev.test_start < a.test_end < b.test_end):
            raise ValueError("look windows must start at test_start and grow")
        if any(lk.earliest_run <= lk.test_end for lk in self.looks):
            raise ValueError("a look may not run before its last test day is over")
        if not (0 < b.gate_ci <= a.gate_ci < 1):
            raise ValueError("the interim gate must be at least as strict as the final one")


class Config(Strict):
    """Root configuration."""

    data_dir: Path
    study_start: dt.date
    listing_start: dt.date
    lockbox: DateSpan
    decision: Decision
    http: Http
    max_plausible_lift_hours: float
    ops_pages: str
    text_gaps: list[Span]
    sources: dict[str, Source]
    dq: list[DqRule]
    stage2: Stage2
    scarcity: Scarcity
    benchmarks: Benchmarks
    trial_log: Path
    stage3: Stage3
    stage4: Stage4
    stage5: Stage5
    stage5b: Stage5b
    final_test: FinalTest


class Secrets(BaseSettings):
    """Credentials; never logged (SecretStr masks them)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ercot_api_username: SecretStr
    ercot_api_password: SecretStr
    ercot_public_api_subscription_key: SecretStr
    alert_webhook_url: SecretStr = SecretStr("")
    anthropic_api_key: SecretStr = SecretStr("")
    pjm_api_key: SecretStr = SecretStr("")  # side project 4 (PJM Data Miner 2)


def load_config(path: Path = Path("config/base.yaml")) -> Config:
    """Read and validate the YAML configuration."""
    cfg = Config.model_validate(yaml.safe_load(path.read_text()))
    cfg.final_test.check(cfg.lockbox)
    return cfg
