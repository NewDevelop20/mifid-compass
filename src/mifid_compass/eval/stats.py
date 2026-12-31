"""Bootstrap confidence intervals and paired comparison of two runs (ADR 0006).

Golden items are the sampling unit: a run's metric is the mean over its items, so its
uncertainty comes from which questions happened to be in the golden set.

- `bootstrap_ci`: percentile interval of the mean of every metric, resampling items with
  replacement (`resamples` times, seeded: the same report always gives the same interval).
- `paired_comparison`: two runs on the *same* items. Per item, d = metric(B) - metric(A).
  The paired bootstrap resamples the d's (interval of the mean difference); the paired
  permutation test flips the sign of each d at random (two-sided p-value of "no
  difference"). Both use the seeded generator; the difference is significant when the
  interval excludes 0 and p < 1 - confidence.
"""

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

Interval = tuple[float, float]


def _percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile (q in [0, 1]) of already sorted values."""
    if not sorted_values:
        raise ValueError("no values")
    pos = q * (len(sorted_values) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def bootstrap_means(
    values: Sequence[float], resamples: int, seed: int, confidence: float = 0.95
) -> Interval:
    """Percentile bootstrap interval of the mean of `values`."""
    if not values:
        raise ValueError("no values")
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(resamples))
    alpha = (1 - confidence) / 2
    return _percentile(means, alpha), _percentile(means, 1 - alpha)


def bootstrap_ci(
    per_item: Sequence[Mapping[str, float]], resamples: int, seed: int, confidence: float = 0.95
) -> dict[str, list[float]]:
    """Interval of the mean of every metric of `per_item` (same resamples for all metrics)."""
    if not per_item:
        return {}
    rng = random.Random(seed)
    n = len(per_item)
    keys = list(per_item[0])
    samples: dict[str, list[float]] = {k: [] for k in keys}
    for _ in range(resamples):
        idx = [rng.randrange(n) for _ in range(n)]
        for k in keys:
            samples[k].append(sum(per_item[i][k] for i in idx) / n)
    alpha = (1 - confidence) / 2
    out: dict[str, list[float]] = {}
    for k, values in samples.items():
        values.sort()
        out[k] = [round(_percentile(values, alpha), 4), round(_percentile(values, 1 - alpha), 4)]
    return out


@dataclass(frozen=True)
class PairedResult:
    metric: str
    n: int
    mean_a: float
    mean_b: float
    diff: float  # mean of B - A
    ci: Interval  # paired bootstrap interval of the difference
    p_value: float  # paired permutation (sign-flip) test, two-sided
    better: int  # items where B > A
    worse: int
    ties: int
    confidence: float

    @property
    def significant(self) -> bool:
        return (self.ci[0] > 0 or self.ci[1] < 0) and self.p_value < 1 - self.confidence


def paired_comparison(
    a: Sequence[float],
    b: Sequence[float],
    metric: str,
    resamples: int,
    seed: int,
    confidence: float = 0.95,
    eps: float = 1e-12,
) -> PairedResult:
    if len(a) != len(b) or not a:
        raise ValueError("paired comparison needs two non-empty lists of the same length")
    d = [y - x for x, y in zip(a, b, strict=True)]
    n = len(d)
    observed = sum(d) / n
    ci = bootstrap_means(d, resamples, seed, confidence)
    rng = random.Random(seed + 1)
    extreme = 0
    for _ in range(resamples):
        flipped = sum(x if rng.random() < 0.5 else -x for x in d) / n
        if abs(flipped) >= abs(observed) - eps:
            extreme += 1
    p_value = (extreme + 1) / (resamples + 1)  # never 0: the observed split counts
    return PairedResult(
        metric=metric, n=n, mean_a=sum(a) / n, mean_b=sum(b) / n, diff=observed, ci=ci,
        p_value=p_value, better=sum(x > eps for x in d), worse=sum(x < -eps for x in d),
        ties=sum(abs(x) <= eps for x in d), confidence=confidence,
    )  # fmt: skip
