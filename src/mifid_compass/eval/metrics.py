"""Retrieval metrics over ranked lists of hashable keys (binary relevance).

All functions are pure. `ranked` is the system output in rank order (already
de-duplicated); `relevant` is the set of correct keys (must not be empty).

- recall@k  = |relevant ∩ top-k| / |relevant|
- hit@k     = 1 if any relevant key is in the top-k, else 0
- RR        = 1 / rank of the first relevant key in `ranked` (0 if none)
- nDCG@k    = DCG@k / IDCG@k, DCG@k = Σ_{i ≤ k, ranked[i] relevant} 1 / log2(i + 1)
              (i is 1-based) and the ideal ranking places min(|relevant|, k) hits first.
"""

import math
from collections.abc import Hashable, Iterable, Mapping, Sequence


def _check(relevant: Iterable[object], k: int | None = None) -> None:
    if not relevant:
        raise ValueError("relevant must not be empty")
    if k is not None and k <= 0:
        raise ValueError("k must be positive")


def recall_at_k[K: Hashable](ranked: Sequence[K], relevant: set[K], k: int) -> float:
    _check(relevant, k)
    return len(relevant.intersection(ranked[:k])) / len(relevant)


def hit_at_k[K: Hashable](ranked: Sequence[K], relevant: set[K], k: int) -> float:
    _check(relevant, k)
    return 1.0 if any(key in relevant for key in ranked[:k]) else 0.0


def first_hit_rank[K: Hashable](ranked: Sequence[K], relevant: set[K]) -> int | None:
    """1-based rank of the first relevant key, or None."""
    _check(relevant)
    for i, key in enumerate(ranked, 1):
        if key in relevant:
            return i
    return None


def reciprocal_rank[K: Hashable](ranked: Sequence[K], relevant: set[K]) -> float:
    rank = first_hit_rank(ranked, relevant)
    return 1.0 / rank if rank else 0.0


def ndcg_at_k[K: Hashable](ranked: Sequence[K], relevant: set[K], k: int) -> float:
    _check(relevant, k)
    dcg = sum(1.0 / math.log2(i + 1) for i, key in enumerate(ranked[:k], 1) if key in relevant)
    ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(len(relevant), k) + 1))
    return dcg / ideal


def item_metrics[K: Hashable](
    ranked: Sequence[K], relevant: set[K], k_values: Sequence[int]
) -> dict[str, float]:
    """All metrics of one query: recall@k, hit@k, ndcg@k for every k, and mrr."""
    out: dict[str, float] = {}
    for k in k_values:
        out[f"recall@{k}"] = recall_at_k(ranked, relevant, k)
        out[f"hit@{k}"] = hit_at_k(ranked, relevant, k)
        out[f"ndcg@{k}"] = ndcg_at_k(ranked, relevant, k)
    out["mrr"] = reciprocal_rank(ranked, relevant)
    return out


def aggregate(per_item: Sequence[Mapping[str, float]]) -> dict[str, float]:
    """Mean of every metric over the items (plus ``n``); empty input gives ``{"n": 0}``."""
    if not per_item:
        return {"n": 0}
    keys = list(per_item[0])
    out: dict[str, float] = {"n": len(per_item)}
    for key in keys:
        out[key] = sum(m[key] for m in per_item) / len(per_item)
    return out
