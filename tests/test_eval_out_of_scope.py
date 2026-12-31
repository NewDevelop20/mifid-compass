from collections import Counter
from pathlib import Path

import pytest
from pydantic import ValidationError

from mifid_compass.eval.config import load_eval_config
from mifid_compass.eval.golden import load_golden, load_out_of_scope
from mifid_compass.eval.schema import OutOfScopeItem, OutOfScopeSet

ROOT = Path(__file__).resolve().parents[1]
CFG = load_eval_config(ROOT / "configs" / "eval.yaml")


def test_repo_out_of_scope_file_loads_and_validates() -> None:
    oos = load_out_of_scope(ROOT / CFG.out_of_scope_path)
    assert len(oos.items) == 12
    assert all(isinstance(i, OutOfScopeItem) for i in oos.items)
    assert all(i.lang == "es" and i.question.strip() and i.reason.strip() for i in oos.items)
    categories = Counter(i.id.split("-")[1] for i in oos.items)
    assert categories == {"reg": 4, "mifid": 3, "advice": 3, "other": 2}


def test_out_of_scope_questions_are_not_golden_questions() -> None:
    golden = load_golden(ROOT / CFG.golden_path)
    assert golden is not None
    oos = load_out_of_scope(ROOT / CFG.out_of_scope_path)
    golden_questions = {i.question for i in golden.items} | {i.question_es for i in golden.items}
    assert not {i.question for i in oos.items} & golden_questions


@pytest.mark.parametrize(
    "item",
    [
        {"id": "oos-reg-01", "question": "x", "lang": "es"},  # no reason
        {"id": "oos-reg-01", "question": "", "lang": "es", "reason": "r"},  # empty question
        {"id": "oos-reg-01", "question": "x", "lang": "fr", "reason": "r"},  # unsupported language
        {"id": "reg-1", "question": "x", "lang": "es", "reason": "r"},  # bad id
    ],
)
def test_invalid_items_are_rejected(item: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        OutOfScopeItem.model_validate(item)


def test_duplicate_ids_are_rejected() -> None:
    item = {"id": "oos-other-01", "question": "x", "lang": "es", "reason": "r"}
    with pytest.raises(ValidationError, match="duplicate"):
        OutOfScopeSet.model_validate({"items": [item, item]})
