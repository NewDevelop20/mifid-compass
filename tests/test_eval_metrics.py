"""Retrieval metrics on hand-computed cases."""

import math

import pytest

from mifid_compass.eval.metrics import (
    aggregate,
    first_hit_rank,
    hit_at_k,
    item_metrics,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank,
)

RANKED = ["a", "x", "b", "y", "c"]
RELEVANT = {"a", "b", "c", "d"}  # 4 relevant, 3 of them retrieved at ranks 1, 3, 5


@pytest.mark.parametrize(
    ("k", "expected"), [(1, 1 / 4), (2, 1 / 4), (3, 2 / 4), (5, 3 / 4), (20, 3 / 4)]
)
def test_recall_at_k(k: int, expected: float) -> None:
    assert recall_at_k(RANKED, RELEVANT, k) == pytest.approx(expected)


def test_hit_at_k() -> None:
    assert hit_at_k(["x", "b"], {"b"}, 1) == 0.0
    assert hit_at_k(["x", "b"], {"b"}, 2) == 1.0
    assert hit_at_k(RANKED, RELEVANT, 1) == 1.0


def test_reciprocal_rank_and_first_hit() -> None:
    assert reciprocal_rank(RANKED, RELEVANT) == 1.0  # "a" at rank 1
    assert reciprocal_rank(RANKED, {"b"}) == pytest.approx(1 / 3)
    assert first_hit_rank(RANKED, {"c"}) == 5
    assert first_hit_rank(RANKED, {"z"}) is None
    assert reciprocal_rank(RANKED, {"z"}) == 0.0


def test_ndcg_hand_computed() -> None:
    # k=3: hits at ranks 1 and 3 -> DCG = 1/log2(2) + 1/log2(4) = 1 + 0.5 = 1.5
    # ideal = min(4, 3) = 3 hits -> IDCG = 1 + 1/log2(3) + 1/log2(4) = 2.130930
    assert ndcg_at_k(RANKED, RELEVANT, 3) == pytest.approx(1.5 / (1.5 + 1 / math.log2(3)))
    assert ndcg_at_k(RANKED, RELEVANT, 3) == pytest.approx(0.703918, abs=1e-6)
    # a single relevant unit at rank 2: DCG = 1/log2(3) = 0.630930, IDCG = 1 (min(1, 10) = 1)
    assert ndcg_at_k(["x", "a"], {"a"}, 10) == pytest.approx(0.630930, abs=1e-6)
    # perfect ranking
    assert ndcg_at_k(["a", "b"], {"a", "b"}, 5) == pytest.approx(1.0)
    assert ndcg_at_k(["x", "y"], {"a"}, 2) == 0.0


def test_item_metrics_and_aggregate() -> None:
    m1 = item_metrics(["a", "x"], {"a"}, [1, 2])  # perfect
    m2 = item_metrics(["x", "a"], {"a"}, [1, 2])  # hit at rank 2
    assert m1 == {"recall@1": 1.0, "hit@1": 1.0, "ndcg@1": 1.0,
                  "recall@2": 1.0, "hit@2": 1.0, "ndcg@2": 1.0, "mrr": 1.0}  # fmt: skip
    assert m2["recall@1"] == 0.0 and m2["recall@2"] == 1.0 and m2["mrr"] == 0.5
    agg = aggregate([m1, m2])
    assert agg["n"] == 2
    assert agg["recall@1"] == pytest.approx(0.5)
    assert agg["mrr"] == pytest.approx(0.75)
    assert agg["ndcg@2"] == pytest.approx((1 + 1 / math.log2(3)) / 2)
    assert aggregate([]) == {"n": 0}


@pytest.mark.parametrize(
    "call",
    [
        lambda: recall_at_k(["a"], set(), 5),
        lambda: ndcg_at_k(["a"], set(), 5),
        lambda: reciprocal_rank(["a"], set()),
        lambda: recall_at_k(["a"], {"a"}, 0),
    ],
)
def test_invalid_input(call: object) -> None:
    with pytest.raises(ValueError):
        call()  # type: ignore[operator]
