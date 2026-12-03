from __future__ import annotations

import datetime as dt
import io
import json
import zipfile
from pathlib import Path

import pytest

from ercot_signal import pipeline
from ercot_signal.catalog import Catalog
from ercot_signal.config import Config, load_config
from ercot_signal.timeutil import UTC

ROOT = Path(__file__).parent.parent
FETCHED = dt.datetime(2026, 11, 25, tzinfo=UTC)


def utc(*a: int) -> dt.datetime:
    return dt.datetime(*a, tzinfo=UTC)  # type: ignore[misc,arg-type]


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    c = load_config(ROOT / "config/base.yaml")
    return c.model_copy(update={"data_dir": tmp_path})


@pytest.fixture
def cat(cfg: Config) -> Catalog:
    return Catalog(cfg.data_dir)


def recorded() -> list[dict[str, str]]:
    return json.loads((ROOT / "tests/fixtures/docs.json").read_text())


def bulk_zip(docs: list[tuple[int, str, bytes]]) -> bytes:
    """Same layout as ERCOT: a zip of per-document zips named '<docid>.<file>.zip'."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for doc_id, name, body in docs:
            inner = io.BytesIO()
            with zipfile.ZipFile(inner, "w") as zi:
                zi.writestr(name, body)
            z.writestr(f"{doc_id}.{name}.zip", inner.getvalue())
    return out.getvalue()


def load_docs(cat: Catalog, cfg: Config, docs: list[dict[str, str]]) -> None:
    by_source: dict[str, list[dict[str, str]]] = {}
    for d in docs:
        by_source.setdefault(d["source"], []).append(d)
    for source, ds in by_source.items():
        emil = cfg.sources[source].emil_id
        cat.add_docs(
            [(int(d["doc_id"]), emil, d["name"], dt.datetime.fromisoformat(d["posted_at"])) for d in ds]
        )
    cat.assign_availability(cfg.max_plausible_lift_hours)
    for source, ds in by_source.items():
        items = [(int(d["doc_id"]), d["file"], d["text"].encode()) for d in ds]
        body = bulk_zip(items)
        sha = cat.put_raw(source, body, "test", FETCHED, ".zip")
        cat.mark_fetched({i: f"{i}.{n}.zip" for i, n, _ in items}, sha, FETCHED)


@pytest.fixture
def store(cat: Catalog, cfg: Config) -> Config:
    """Vintage store built from the recorded real documents."""
    load_docs(cat, cfg, recorded())
    pipeline.normalise(cat, cfg)
    return cfg
