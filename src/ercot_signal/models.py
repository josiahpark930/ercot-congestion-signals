"""Forecast models. All take a float matrix X (NaN allowed) and are seeded and deterministic.

* LgbmQuantile - primary: one LightGBM model per quantile, outputs sorted per row so quantiles
  never cross (rearrangement; how often sorting changed anything is reported).
* TwoPart      - tail model: P(DART >= +X), P(DART <= -X), and the median overshoot given each.
* RidgeQuantile - sanity check: ridge mean plus empirical training-residual quantiles.
* Qrf          - reference: quantile regression forest (Meinshausen 2006) from leaf co-membership.
* LgbmBinary / LogisticRidge - scarcity probabilities.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import lightgbm as lgb
import numpy as np
from numpy.typing import NDArray
from sklearn.ensemble import RandomForestRegressor
from sklearn.linear_model import LogisticRegression, Ridge

Arr = NDArray[np.float64]


def _lgb_params(params: dict[str, Any], seed: int) -> dict[str, Any]:
    return {
        **params,
        "random_state": seed,
        "deterministic": True,
        "force_row_wise": True,
        "n_jobs": 4,
        "verbose": -1,
    }


def _monotone(names: Sequence[str], signs: dict[str, int] | None) -> list[int] | None:
    if not signs:
        return None
    unknown = set(signs) - set(names)
    if unknown:
        raise ValueError(f"monotone constraint on unknown features {sorted(unknown)}")
    return [signs.get(n, 0) for n in names]


class LgbmQuantile:
    """One LightGBM per quantile level, rearranged to be non-crossing."""

    def __init__(
        self,
        taus: Sequence[float],
        params: dict[str, Any],
        seed: int,
        names: Sequence[str],
        monotone: dict[str, int] | None = None,
    ) -> None:
        self.taus = list(taus)
        self.models = [
            lgb.LGBMRegressor(
                objective="quantile",
                alpha=t,
                monotone_constraints=_monotone(names, monotone),
                **_lgb_params(params, seed),
            )
            for t in self.taus
        ]
        self.crossings = 0

    def fit(self, X: Arr, y: Arr) -> LgbmQuantile:
        """Fit every quantile model."""
        for m in self.models:
            m.fit(X, y)
        return self

    def predict(self, X: Arr) -> Arr:
        """(n, len(taus)) sorted quantiles; counts rows that needed sorting."""
        raw = np.column_stack([m.predict(X) for m in self.models])
        self.crossings = int((np.diff(raw, axis=1) < 0).any(axis=1).sum())
        return np.sort(raw, axis=1)


class _Prep:
    """Median imputation and standardisation fitted on training rows."""

    def fit(self, X: Arr) -> _Prep:
        self.med = np.nanmedian(X, axis=0)
        self.med = np.where(np.isnan(self.med), 0.0, self.med)
        Z = self._impute(X)
        self.mu, self.sd = Z.mean(axis=0), Z.std(axis=0)
        self.sd = np.where(self.sd == 0, 1.0, self.sd)
        return self

    def _impute(self, X: Arr) -> Arr:
        return np.where(np.isnan(X), self.med, X)

    def transform(self, X: Arr) -> Arr:
        return (self._impute(X) - self.mu) / self.sd


class RidgeQuantile:
    """Ridge mean plus training-residual quantiles (a deliberately simple sanity check)."""

    def __init__(self, taus: Sequence[float], alpha: float) -> None:
        self.taus = list(taus)
        self.alpha = alpha

    def fit(self, X: Arr, y: Arr) -> RidgeQuantile:
        """Fit the mean and store residual quantiles."""
        self.prep = _Prep().fit(X)
        self.m = Ridge(alpha=self.alpha).fit(self.prep.transform(X), y)
        self.resid_q = np.quantile(y - self.m.predict(self.prep.transform(X)), self.taus)
        return self

    def predict(self, X: Arr) -> Arr:
        """(n, len(taus)) quantiles."""
        mean = self.m.predict(self.prep.transform(X))
        return np.asarray(mean[:, None] + self.resid_q[None, :], dtype=np.float64)


def weighted_quantiles(values: Arr, weights: Arr, taus: Sequence[float]) -> Arr:
    """Quantiles of each row's weighted empirical distribution over `values` (weights: (n, m))."""
    order = np.argsort(values)
    v, w = values[order], weights[:, order]
    cdf = np.cumsum(w, axis=1)
    cdf /= cdf[:, -1:]
    out = np.empty((w.shape[0], len(taus)))
    for j, t in enumerate(taus):
        idx = np.minimum((cdf < t).sum(axis=1), len(v) - 1)
        out[:, j] = v[idx]
    return out


class Qrf:
    """Quantile regression forest: training targets weighted by shared-leaf membership."""

    def __init__(self, taus: Sequence[float], params: dict[str, Any], seed: int) -> None:
        self.taus = list(taus)
        self.rf = RandomForestRegressor(**params, random_state=seed, n_jobs=4)

    def fit(self, X: Arr, y: Arr) -> Qrf:
        """Grow the forest and remember training leaves."""
        self.rf.fit(X, y)
        self.y = y.astype(np.float64)
        self.leaves = self.rf.apply(X)
        return self

    def predict(self, X: Arr) -> Arr:
        """(n, len(taus)) quantiles."""
        test = self.rf.apply(X)
        w = np.zeros((X.shape[0], len(self.y)))
        for k in range(self.leaves.shape[1]):
            tr = self.leaves[:, k]
            same = test[:, k][:, None] == tr[None, :]
            size = np.bincount(tr)[tr]
            w += same / size[None, :]
        return weighted_quantiles(self.y, w, self.taus)


class LgbmBinary:
    """LightGBM probability of a 0/1 event."""

    def __init__(
        self, params: dict[str, Any], seed: int, names: Sequence[str], monotone: dict[str, int] | None = None
    ) -> None:
        self.m = lgb.LGBMClassifier(
            objective="binary", monotone_constraints=_monotone(names, monotone), **_lgb_params(params, seed)
        )
        self.const: float | None = None

    def fit(self, X: Arr, y: Arr) -> LgbmBinary:
        """Fit, or fall back to the training rate when one class is absent."""
        if len(np.unique(y)) < 2:
            self.const = float(y.mean()) if len(y) else 0.0
        else:
            self.m.fit(X, y)
        return self

    def predict(self, X: Arr) -> Arr:
        """P(event) per row."""
        if self.const is not None:
            return np.full(X.shape[0], self.const)
        return np.asarray(self.m.predict_proba(X), dtype=np.float64)[:, 1]


class LogisticRidge:
    """L2 logistic regression on imputed, standardised features."""

    def __init__(self, alpha: float) -> None:
        self.alpha = alpha
        self.const: float | None = None

    def fit(self, X: Arr, y: Arr) -> LogisticRidge:
        """Fit, or fall back to the training rate when one class is absent."""
        if len(np.unique(y)) < 2:
            self.const = float(y.mean()) if len(y) else 0.0
            return self
        self.prep = _Prep().fit(X)
        self.m = LogisticRegression(C=1 / self.alpha, max_iter=2000).fit(self.prep.transform(X), y)
        return self

    def predict(self, X: Arr) -> Arr:
        """P(event) per row."""
        if self.const is not None:
            return np.full(X.shape[0], self.const)
        return np.asarray(self.m.predict_proba(self.prep.transform(X))[:, 1], dtype=np.float64)


class TwoPart:
    """Tail model: event probabilities for DART >= +X and <= -X, and the median size beyond X."""

    MIN_TAIL = 100

    def __init__(self, x: float, params: dict[str, Any], seed: int, names: Sequence[str]) -> None:
        self.x = x
        self.up = LgbmBinary(params, seed, names)
        self.down = LgbmBinary(params, seed, names)
        self.params, self.seed, self.names = params, seed, names

    def _size(self, X: Arr, over: Arr) -> LgbmQuantile | float:
        if len(over) < self.MIN_TAIL:
            return float(np.median(over)) if len(over) else 0.0
        return LgbmQuantile([0.5], self.params, self.seed, self.names).fit(X, over)

    def fit(self, X: Arr, y: Arr) -> TwoPart:
        """Fit both classifiers and both conditional-size parts."""
        up, down = y >= self.x, y <= -self.x
        self.up.fit(X, up.astype(np.float64))
        self.down.fit(X, down.astype(np.float64))
        self.size_up = self._size(X[up], y[up] - self.x)
        self.size_down = self._size(X[down], -y[down] - self.x)
        return self

    @staticmethod
    def _sz(m: LgbmQuantile | float, X: Arr) -> Arr:
        return np.full(X.shape[0], m) if isinstance(m, float) else np.asarray(m.predict(X)[:, 0])

    def predict(self, X: Arr) -> dict[str, Arr]:
        """p_up, p_down and median overshoot sizes (dollars beyond X)."""
        return {
            "p_up": self.up.predict(X),
            "p_down": self.down.predict(X),
            "size_up": self._sz(self.size_up, X),
            "size_down": self._sz(self.size_down, X),
        }


class AnchoredQuantile:
    """Quantiles = market quantiles + a learned, damped shift (one LightGBM per level).

    Each model starts from the market's quantile for its row (`init_score`), so the trees only learn
    the departure from the market; with no usable signal the forecast stays at the market. LightGBM
    does not store `init_score`, so the base is added back at prediction.
    """

    def __init__(
        self, taus: Sequence[float], params: dict[str, Any], seed: int, names: Sequence[str]
    ) -> None:
        self.taus = list(taus)
        self.models = [
            lgb.LGBMRegressor(objective="quantile", alpha=t, **_lgb_params(params, seed)) for t in self.taus
        ]
        self.crossings = 0

    def fit(self, X: Arr, y: Arr, base: Arr) -> AnchoredQuantile:
        """`base` is (n, len(taus)) market quantiles for the training rows."""
        for j, m in enumerate(self.models):
            m.fit(X, y, init_score=base[:, j])
        return self

    def predict(self, X: Arr, base: Arr) -> Arr:
        """(n, len(taus)) sorted quantiles."""
        raw = base + np.column_stack([m.predict(X) for m in self.models])
        self.crossings = int((np.diff(raw, axis=1) < 0).any(axis=1).sum())
        return np.sort(raw, axis=1)
