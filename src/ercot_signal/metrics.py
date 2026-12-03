"""Forecast scores. Pure Python so they are easy to test and audit."""

from __future__ import annotations

import math
from collections.abc import Sequence


def pinball(y: float, pred: float, tau: float) -> float:
    """Quantile (pinball) loss of one prediction."""
    d = y - pred
    return max(tau * d, (tau - 1) * d)


def mean_pinball(ys: Sequence[float], preds: Sequence[Sequence[float]], taus: Sequence[float]) -> float:
    """Pinball loss averaged over observations and quantile levels."""
    if not ys:
        return math.nan
    total = sum(pinball(y, p[i], t) for y, p in zip(ys, preds, strict=True) for i, t in enumerate(taus))
    return total / (len(ys) * len(taus))


def skill(score: float, reference: float) -> float:
    """1 - score/reference (positive = better than the reference)."""
    return math.nan if reference == 0 else 1 - score / reference


def coverage(ys: Sequence[float], lo: Sequence[float], hi: Sequence[float]) -> float:
    """Share of observations inside [lo, hi]."""
    if not ys:
        return math.nan
    return sum(lo_ <= y <= hi_ for y, lo_, hi_ in zip(ys, lo, hi, strict=True)) / len(ys)


def brier(ys: Sequence[float], ps: Sequence[float]) -> float:
    """Mean squared error of probabilities against 0/1 outcomes."""
    if not ys:
        return math.nan
    return sum((p - y) ** 2 for y, p in zip(ys, ps, strict=True)) / len(ys)


def average_precision(ys: Sequence[float], ps: Sequence[float]) -> float:
    """Area under the precision-recall curve (step-wise, ties grouped)."""
    pos = sum(ys)
    if pos == 0:
        return math.nan
    pairs = sorted(zip(ps, ys, strict=True), key=lambda t: -t[0])
    ap, tp, fp, i = 0.0, 0, 0, 0
    while i < len(pairs):
        j = i
        group_tp = 0
        while j < len(pairs) and pairs[j][0] == pairs[i][0]:
            group_tp += int(pairs[j][1])
            j += 1
        tp += group_tp
        fp += (j - i) - group_tp
        ap += (group_tp / pos) * (tp / (tp + fp))
        i = j
    return ap


def pearson(xs: Sequence[float], ys: Sequence[float]) -> float:
    """Pearson correlation; NaN when either side is constant."""
    n = len(xs)
    if n < 2:
        return math.nan
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    return math.nan if sxx == 0 or syy == 0 else sxy / math.sqrt(sxx * syy)


def day_losses(days: Sequence[object], losses: Sequence[float]) -> dict[object, float]:
    """Sum of per-hour losses for each day (days in first-seen order)."""
    out: dict[object, float] = {}
    for d, x in zip(days, losses, strict=True):
        out[d] = out.get(d, 0.0) + x
    return out


def block_bootstrap_skill(
    model: Sequence[float], ref: Sequence[float], reps: int, block: int, seed: int, ci: float
) -> tuple[float, float, float]:
    """Skill 1 - sum(model)/sum(ref) over days, with a circular block bootstrap CI.

    Inputs are per-day loss totals in date order (same days for both). Returns (point, lo, hi).
    """
    import random

    n = len(model)
    if n == 0 or n != len(ref):
        return math.nan, math.nan, math.nan
    point = skill(sum(model), sum(ref))
    rng = random.Random(seed)
    block = max(1, min(block, n))
    stats = []
    for _ in range(reps):
        sm = sr = 0.0
        taken = 0
        while taken < n:
            s = rng.randrange(n)
            for k in range(min(block, n - taken)):
                i = (s + k) % n
                sm += model[i]
                sr += ref[i]
            taken += block
        stats.append(skill(sm, sr))
    stats.sort()
    a = (1 - ci) / 2
    return point, stats[int(a * (reps - 1))], stats[int((1 - a) * (reps - 1))]


def diebold_mariano(model: Sequence[float], ref: Sequence[float], lag: int) -> tuple[float, float]:
    """DM statistic and two-sided normal p-value on daily loss differences (model - ref).

    Negative statistic = model has lower loss. Newey-West variance with `lag` lags.
    """
    d = [m - r for m, r in zip(model, ref, strict=True)]
    n = len(d)
    if n < 3:
        return math.nan, math.nan
    mean = sum(d) / n
    c = [x - mean for x in d]

    def gamma(k: int) -> float:
        return sum(c[i] * c[i - k] for i in range(k, n)) / n

    var = gamma(0) + 2 * sum((1 - k / (lag + 1)) * gamma(k) for k in range(1, min(lag, n - 1) + 1))
    if var <= 0:
        return math.nan, math.nan
    stat = mean / math.sqrt(var / n)
    p = math.erfc(abs(stat) / math.sqrt(2))
    return stat, p
