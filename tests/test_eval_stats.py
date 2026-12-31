"""Bootstrap intervals, paired comparison and the dev/test split of the golden set."""

from pathlib import Path

import pytest

from mifid_compass.eval.compare import MismatchError, compare, render, verdict
from mifid_compass.eval.config import Bootstrap, EvalConfig, load_eval_config
from mifid_compass.eval.golden import load_golden
from mifid_compass.eval.golden_split import (
    GoldenSplit,
    compute_split,
    diff,
    load_split,
    unassigned,
)
from mifid_compass.eval.golden_split import (
    test_quotas as quotas_for,
)
from mifid_compass.eval.schema import GoldenItem, GoldenSet
from mifid_compass.eval.stats import bootstrap_ci, bootstrap_means, paired_comparison

ROOT = Path(__file__).resolve().parents[1]
BOOT = Bootstrap(resamples=1000, seed=7)

# --- bootstrap -------------------------------------------------------------------------------


def test_bootstrap_interval_contains_the_mean_and_is_reproducible() -> None:
    values = [0.0] * 30 + [1.0] * 10  # mean 0.25
    lo, hi = bootstrap_means(values, 1000, seed=1)
    assert lo < 0.25 < hi and lo > 0.1 and hi < 0.4
    assert bootstrap_means(values, 1000, seed=1) == (lo, hi)
    assert bootstrap_means([0.5] * 5, 200, seed=1) == (0.5, 0.5)
    with pytest.raises(ValueError):
        bootstrap_means([], 100, seed=1)


def test_bootstrap_ci_per_metric() -> None:
    per_item = [{"mrr": 1.0, "recall@10": 1.0}] * 5 + [{"mrr": 0.0, "recall@10": 1.0}] * 5
    ci = bootstrap_ci(per_item, 1000, seed=3)
    assert set(ci) == {"mrr", "recall@10"}
    assert ci["recall@10"] == [1.0, 1.0]
    assert ci["mrr"][0] < 0.5 < ci["mrr"][1]
    assert bootstrap_ci([], 1000, seed=3) == {}
    # a wider confidence gives a wider interval
    wide = bootstrap_ci(per_item, 1000, seed=3, confidence=0.99)["mrr"]
    assert wide[0] <= ci["mrr"][0] and wide[1] >= ci["mrr"][1]


# --- paired comparison -----------------------------------------------------------------------


def test_paired_comparison_detects_a_consistent_gain() -> None:
    a = [0.2, 0.5, 0.0, 0.3, 0.1, 0.4, 0.0, 0.2, 0.5, 0.1] * 3
    b = [x + 0.2 for x in a]
    r = paired_comparison(a, b, "mrr", 1000, seed=5)
    assert r.diff == pytest.approx(0.2) and r.better == 30 and r.worse == r.ties == 0
    assert r.ci[0] > 0 and r.p_value < 0.01 and r.significant


def test_paired_comparison_noise_is_not_significant() -> None:
    a = [1.0, 0.0] * 10
    b = [0.0, 1.0] * 10  # same mean, every item changes
    r = paired_comparison(a, b, "mrr", 1000, seed=5)
    assert r.diff == 0 and r.better == r.worse == 10 and not r.significant
    r2 = paired_comparison(a, a, "mrr", 1000, seed=5)
    assert r2.ties == 20 and r2.p_value == 1.0 and not r2.significant
    with pytest.raises(ValueError):
        paired_comparison([1.0], [1.0, 0.0], "mrr", 100, seed=5)


def report(label: str, values: dict[str, tuple[float, float]], split: str = "dev") -> dict:  # type: ignore[type-arg]
    return {"label": label, "config": {"split": split},
            "items": [{"id": i, "metrics": {"mrr": m, "recall@10": r}}
                      for i, (m, r) in values.items()]}  # fmt: skip


def test_compare_reports_and_acceptance_rule() -> None:
    ids = [f"q-{i}" for i in range(30)]
    a = report("A", {i: (0.2, 0.5) for i in ids})
    better_mrr = report("B", {i: (0.5, 0.5) for i in ids})
    results, dropped = compare(a, better_mrr, BOOT)
    assert dropped == 0 and [r.metric for r in results] == ["mrr", "recall@10"]
    assert verdict(results).startswith("ACCEPT: significant gain in mrr")
    out = render(a, better_mrr, results, dropped)
    assert "| mrr | 30 | 0.200 | 0.500 | +0.300 |" in out and "30 / 0 / 0" in out

    trade_off = report("C", {i: (0.5, 0.2) for i in ids})
    assert verdict(compare(a, trade_off, BOOT)[0]).startswith(
        "REJECT: significant loss in recall@10"
    )
    assert verdict(compare(a, a, BOOT)[0]).startswith("NO DIFFERENCE")

    fewer = report("D", {i: (0.2, 0.5) for i in ids[:20]}, split="test")
    results, dropped = compare(a, fewer, BOOT)
    assert results[0].n == 20 and dropped == 10
    assert "WARNING: different splits (dev vs test)" in render(a, fewer, results, dropped)
    with pytest.raises(MismatchError):
        compare(a, fewer, BOOT, strict=True)


# --- dev/test split --------------------------------------------------------------------------


def cfg() -> EvalConfig:
    return load_eval_config(ROOT / "configs" / "eval.yaml")


def g_item(source: str, section: str, n: int) -> GoldenItem:
    return GoldenItem(id=f"{source}:q-{section}.{n}", question="q", question_lang="en",
                      reference_answer="a", source_doc=source, source_unit=f"q-{section}.{n}",
                      section=section)  # fmt: skip


def test_quotas_give_a_third_per_source_even_with_small_sections() -> None:
    sizes = {"1": 1, "2": 1, "3": 1, "4": 2, "5": 1, "6": 3}  # 9 items -> 3 in test
    q = quotas_for(sizes, 1 / 3, "seed", "esma")
    assert sum(q.values()) == 3 and q["6"] >= 1 and all(q[s] <= n for s, n in sizes.items())
    assert quotas_for(sizes, 1 / 3, "seed", "esma") == q


def test_split_is_stratified_deterministic_and_stable() -> None:
    items = [g_item("esma", s, n) for s in "123" for n in range(1, 7)]
    items += [g_item("cnmv", s, 1) for s in "456789"]
    golden = GoldenSet(seed="s", items=items)
    split = compute_split(golden, cfg())
    assert compute_split(golden, cfg()) == split
    test = set(split.test)
    assert len(test) == 6 + 2 and len(split.dev) == 16
    for s in "123":  # 6 items per ESMA section -> 2 in test each
        assert sum(f"esma:q-{s}." in i for i in test) == 2
    assert sum(i.startswith("cnmv") for i in test) == 2
    assert [i for i in split.dev + split.test] != [] and not set(split.dev) & test
    # a new item is unassigned in the frozen split, and moves at most a few items
    bigger = golden.model_copy(update={"items": [*items, g_item("esma", "1", 7)]})
    assert unassigned(split, bigger) == ["esma:q-1.7"]
    assert len(diff(split, compute_split(bigger, cfg()))) <= 3
    with pytest.raises(ValueError, match="both in dev and test"):
        GoldenSplit(seed="s", test_fraction=0.3, dev=["a"], test=["a"])


def test_select_keeps_golden_order() -> None:
    golden = GoldenSet(seed="s", items=[g_item("esma", "1", n) for n in range(1, 4)])
    split = GoldenSplit(seed="s", test_fraction=0.3, dev=["esma:q-1.3", "esma:q-1.1"],
                        test=["esma:q-1.2"])  # fmt: skip
    assert [i.id for i in split.select(golden, "dev").items] == ["esma:q-1.1", "esma:q-1.3"]
    assert [i.id for i in split.select(golden, "test").items] == ["esma:q-1.2"]
    assert split.select(golden, "all") is golden


def test_repo_split_is_frozen_and_covers_the_golden_set() -> None:
    c = cfg()
    golden, split = load_golden(ROOT / c.golden_path), load_split(ROOT / c.golden_split_path)
    assert golden is not None and split is not None
    assert unassigned(split, golden) == []
    assert diff(split, compute_split(golden, c)) == []  # reproducible from the seed
    for source in {i.source_doc for i in golden.items}:
        n = sum(i.source_doc == source for i in golden.items)
        n_test = sum(i.startswith(source + ":") for i in split.test)
        assert n_test == int(n / 3 + 0.5)


def test_verdict_respects_lower_is_better_metrics() -> None:
    from mifid_compass.eval.compare import verdict
    from mifid_compass.eval.stats import paired_comparison

    a, b = [1.0] * 20 + [0.0] * 10, [0.0] * 30
    fewer_abstentions = paired_comparison(a, b, "false_abstention", 500, 1)
    assert fewer_abstentions.significant and fewer_abstentions.diff < 0
    assert verdict([fewer_abstentions]).startswith("ACCEPT")
    worse_correctness = paired_comparison(a, b, "answer_correctness", 500, 1)
    assert verdict([worse_correctness]).startswith("REJECT")


def test_render_counts_better_items_in_the_metric_direction() -> None:
    from mifid_compass.eval.compare import _better_worse
    from mifid_compass.eval.stats import paired_comparison

    r = paired_comparison([1.0] * 15 + [0.0] * 30, [0.0] * 45, "false_abstention", 200, 1)
    assert _better_worse(r) == "15 / 0"  # 15 items stopped abstaining: better for B
