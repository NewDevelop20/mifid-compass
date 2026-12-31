"""Quick CI evaluation: item selection and failure rules."""

from pathlib import Path

import pytest

from mifid_compass.eval.config import load_eval_config
from mifid_compass.eval.golden import load_golden
from mifid_compass.eval.golden_split import load_split
from mifid_compass.eval.quick import (
    generation_failures,
    load_quick_config,
    markdown,
    retrieval_failures,
    select,
)

ROOT = Path(__file__).resolve().parents[1]
CFG = load_quick_config(ROOT / "configs/quick_eval.yaml")
EVAL = load_eval_config(ROOT / "configs/eval.yaml")


def test_repo_items_are_ten_dev_questions() -> None:
    golden, split = load_golden(ROOT / EVAL.golden_path), load_split(ROOT / EVAL.golden_split_path)
    assert golden is not None and split is not None
    assert len(select(golden, split, CFG.items).items) == 10
    with pytest.raises(ValueError, match="outside the dev split"):
        select(golden, split, [split.test[0]])
    with pytest.raises(ValueError, match="repeated"):
        select(golden, split, [split.dev[0], split.dev[0]])


def test_floors() -> None:
    assert retrieval_failures({"recall@10": 0.717, "mrr": 0.867}, CFG) == []
    assert retrieval_failures({"recall@10": 0.4, "mrr": 0.867}, CFG) == ["recall@10 0.400 < 0.600"]


def test_generation_fails_only_on_broken_answers() -> None:
    ok = {"id": "a", "abstained": True, "invalid_citations": []}
    bad = {"id": "b", "abstained": False, "invalid_citations": ["S99"]}
    failures = generation_failures([ok, bad, {"id": "c", "error": "generator: no JSON"}])
    assert failures == ["b: cites missing sources ['S99']", "c: generator: no JSON"]
    text = markdown("t", {"mrr": 0.5}, failures)
    assert "| mrr | 0.500 |" in text and text.count("❌") == 2
