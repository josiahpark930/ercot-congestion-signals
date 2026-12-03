"""Part B: local sentence embeddings of Operations Messages, reduced by PCA fitted on training items only.

Embeddings are computed once per distinct text (cached by text hash). The PCA is not fitted here:
`fit_pca` must be called per walk-forward fold with only items published before that fold's training
cutoff, and `day_components` then maps each decision day to the decayed mean of its recent items.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from sklearn.decomposition import PCA

from . import log

EMB_FILE = "derived/ops_embeddings.npz"


def text_hash(text: str) -> str:
    """Stable id of a text."""
    return hashlib.sha256(text.encode()).hexdigest()[:24]


def embed_items(data_dir: Path, model_name: str, items: Sequence[dict[str, Any]]) -> Path:
    """Embed every distinct text (adds only texts not already in the file)."""
    from sentence_transformers import SentenceTransformer

    path = data_dir / EMB_FILE
    have: dict[str, NDArray[np.float32]] = {}
    if path.exists():
        z = np.load(path, allow_pickle=False)
        if str(z["model"]) == model_name:
            have = dict(zip(z["ids"].tolist(), z["vecs"], strict=True))
    todo = {text_hash(it["text"]): it["text"] for it in items if text_hash(it["text"]) not in have}
    if todo:
        model = SentenceTransformer(model_name, device="cpu")
        vecs = model.encode(
            list(todo.values()), batch_size=64, normalize_embeddings=True, show_progress_bar=False
        )
        have.update(zip(todo.keys(), np.asarray(vecs, dtype=np.float32), strict=True))
    ids = sorted(have)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(path, ids=np.array(ids), vecs=np.stack([have[i] for i in ids]), model=np.array(model_name))
    log.info("embeddings", total=len(ids), new=len(todo), model=model_name)
    return path


def load(data_dir: Path) -> dict[str, NDArray[np.float32]]:
    """{text hash: unit vector}."""
    z = np.load(data_dir / EMB_FILE, allow_pickle=False)
    return dict(zip(z["ids"].tolist(), z["vecs"], strict=True))


def fit_pca(vectors: NDArray[np.float32], k: int, seed: int) -> PCA:
    """PCA on training-fold vectors only."""
    if len(vectors) < k:
        raise ValueError(f"need at least {k} training items, got {len(vectors)}")
    return PCA(n_components=k, random_state=seed).fit(vectors)


def day_components(
    pca: PCA,
    emb: dict[str, NDArray[np.float32]],
    items: Sequence[dict[str, Any]],
    decision_times: dict[dt.date, dt.datetime],
    lookback_h: float,
    tau_h: float,
) -> dict[dt.date, list[float]]:
    """Per decision day: decay-weighted mean PCA components of items published in the lookback window.

    `items` carry text and published_at; only items published strictly before each decision time
    count. Days with no items get zeros (and are distinguishable through the message counts).
    """
    k = pca.n_components_
    comps = {text_hash(it["text"]): None for it in items}
    ids = [h for h in comps if h in emb]
    proj = dict(zip(ids, pca.transform(np.stack([emb[h] for h in ids])), strict=True)) if ids else {}
    out: dict[dt.date, list[float]] = {}
    for day, t in decision_times.items():
        lo = t - dt.timedelta(hours=lookback_h)
        acc, wsum = np.zeros(k), 0.0
        for it in items:
            p = it["published_at"]
            h = text_hash(it["text"])
            if lo <= p < t and h in proj:
                w = math.exp(-(t - p).total_seconds() / 3600 / tau_h)
                acc += w * proj[h]
                wsum += w
        out[day] = (acc / wsum).tolist() if wsum else [0.0] * k
    return out


def save_meta(data_dir: Path, info: dict[str, Any]) -> None:
    """Record what the embedding file contains."""
    (data_dir / EMB_FILE).with_suffix(".json").write_text(json.dumps(info, indent=1, default=str))
