"""Scope filter (ADR 0014): unit patterns, the decision rule and the repository files."""

import hashlib
import json
from collections import Counter
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from mifid_compass.eval.config import load_eval_config
from mifid_compass.eval.golden import load_golden
from mifid_compass.eval.golden_split import load_split
from mifid_compass.eval.scope import ScopeItem, load_scope_set, run, summarise
from mifid_compass.generation.answer import AnswerGenerator
from mifid_compass.generation.config import GenerationConfig
from mifid_compass.generation.scope import _RANGE, ScopeFilter, Topic, matches
from mifid_compass.ingest.manifest import load_manifest
from mifid_compass.ingest.parse import PARSERS
from mifid_compass.llm import FakeLLM
from mifid_compass.retrieval.hybrid import Hit
from tests.test_generation import _hit

ROOT = Path(__file__).resolve().parents[1]
CFG = load_eval_config(ROOT / "configs" / "eval.yaml")


@pytest.fixture
def scope(monkeypatch: pytest.MonkeyPatch) -> ScopeFilter:
    monkeypatch.chdir(ROOT)  # acts_config is relative to the repository
    found = ScopeFilter.from_file(Path("configs/scope.yaml"))
    assert found is not None
    return found


@pytest.mark.parametrize(
    ("pattern", "unit", "expected"),
    [
        ("art-17", "art-17", True),
        ("art-17", "art-17a", False),  # exact units do not cover the inserted articles
        ("art-17", "art-170", False),
        ("art-27..38", "art-27da", True),
        ("art-27..38", "art-38o", True),
        ("art-27..38", "art-39a", False),
        ("art-3..13", "art-130", False),
        ("art-3..13", "rec-5", False),
        ("annex-iii", "annex-iii", True),
    ],
)
def test_unit_patterns(pattern: str, unit: str, expected: bool) -> None:
    assert matches(pattern, unit) is expected


@pytest.mark.parametrize("bad", ["17", "art-9..3", "art-a..b", "Article 17"])
def test_bad_patterns_are_rejected(bad: str) -> None:
    with pytest.raises(ValidationError):
        Topic(id="t", label="t", units={"mifid2": [bad]})


def test_rule(scope: ScopeFilter) -> None:
    def topics(*cited: tuple[str, str]) -> list[str]:
        return [t.id for t in scope.rejects(cited)]

    # every language version of an act is the same act
    assert topics(("mifid2-es", "art-17"), ("mifid2-en", "art-17")) == ["algorithmic_trading"]
    assert topics(("mifir-en", "art-4"), ("mifid2-en", "art-57")) == [
        "market_transparency", "position_limits"]  # fmt: skip
    # recitals and definitions do not rescue the answer, and do not condemn it either
    assert topics(("mifid2-en", "art-17"), ("mifid2-en", "rec-59"), ("mifid2-en", "art-4"))
    assert topics(("mifid2-en", "rec-59")) == []
    # one in-scope unit is enough to keep the answer
    assert topics(("mifid2-en", "art-17"), ("mifid2-en", "art-25")) == []
    assert topics(("mifid2-en", "art-17"), ("cnmv-faq-mifid2-es", "q-5.4")) == []
    assert topics() == []


def test_deliberately_unlisted_provisions(scope: ScopeFilter) -> None:
    for unit in ("art-39a", "art-40", "art-42"):  # payment for order flow, intervention
        assert scope.topic_of("mifir-en", unit) is None
    assert scope.topic_of("mifid2-en", "art-42") is None  # third-country firms


def test_golden_dev_labels_are_in_scope(scope: ScopeFilter) -> None:
    """A dev question whose only relevant units are out of scope would be unanswerable."""
    golden, split = load_golden(ROOT / CFG.golden_path), load_split(ROOT / CFG.golden_split_path)
    assert golden is not None and split is not None
    for item in split.select(golden, "dev").items:
        cited = [(CFG.acts[r.act].doc_ids[0] if r.act in CFG.acts else r.act, r.unit_id)
                 for r in item.relevant]  # fmt: skip
        assert scope.rejects(cited) == [], item.id


def test_listed_units_exist_in_the_committed_acts(scope: ScopeFilter) -> None:
    """Typos in configs/scope.yaml (Ley 6/2023 is not committed, so it is not checked)."""
    units: dict[str, set[str]] = {}
    for src in load_manifest(ROOT / "data/manifest.yaml").sources:
        act = CFG.act_of(src.id)
        if act in CFG.acts and src.local_path and src.language == "en" and src.parser:
            units[act] = {u.unit_id for u in PARSERS[src.parser](src, src.local_path).units}
    assert set(units) == {"mifid2", "mifir", "dr-2017-565", "dd-2017-593"}
    for topic in scope.cfg.topics:
        for act, patterns in topic.units.items():
            for p in patterns if act in units else []:
                rng = _RANGE.match(p)
                for q in (f"art-{rng[1]}", f"art-{rng[2]}") if rng else (p,):
                    assert any(u.startswith(q) for u in units[act]), (topic.id, act, q)


def _generator(cited: str, hits: list[Hit]) -> AnswerGenerator:
    reply = json.dumps({"answer": f"Texto {cited}.", "confidence": "high"})
    cfg = GenerationConfig(scope_config=Path("configs/scope.yaml"))
    return AnswerGenerator(FakeLLM(lambda _: reply), cfg, lambda q, k: hits)


HITS = [_hit("mifid2-en", "art-17", "Art. 17.1", "algorithmic trading controls"),
        _hit("mifid2-en", "art-25", "Art. 25.2", "suitability")]  # fmt: skip


def test_generator_replaces_out_of_scope_answers(scope: ScopeFilter) -> None:
    result = _generator("[S1]", HITS).answer("¿Controles?")
    assert result.abstained and result.abstention_reason == "out_of_scope"
    assert "negociación algorítmica" in result.answer and result.citations == []
    assert result.warnings == ["scope_filter: algorithmic_trading"]
    assert not _generator("[S1][S2]", HITS).answer("¿Controles?").abstained
    off = AnswerGenerator(FakeLLM(lambda _: '{"answer": "x [S1]"}'), GenerationConfig())
    assert not off.answer_from_hits("¿Controles?", HITS).abstained


# --- scope questions ---------------------------------------------------------------------------


def test_scope_questions_are_balanced_and_the_split_is_reproducible(scope: ScopeFilter) -> None:
    items = load_scope_set(ROOT / "eval/golden/scope.yaml").items
    assert Counter((i.expected, i.split) for i in items) == {
        ("out", "dev"): 8, ("out", "test"): 8, ("in", "dev"): 8, ("in", "test"): 8}  # fmt: skip
    assert {i.topic for i in items} == {t.id for t in scope.cfg.topics} - {"tax"}

    def key(i: ScopeItem) -> str:
        return hashlib.sha256(f"{CFG.seed}:dev-test:{i.id}".encode()).hexdigest()

    for item in items:
        pair = [i for i in items if (i.topic, i.expected) == (item.topic, item.expected)]
        assert (item.split == "test") == (item is min(pair, key=key)), item.id


def test_run_and_summary(scope: ScopeFilter) -> None:
    items = [i for i in load_scope_set(ROOT / "eval/golden/scope.yaml").items
             if i.split == "dev" and i.topic == "algorithmic_trading"]  # fmt: skip
    rows, stopped = run(items, _generator("[S1]", HITS))
    assert stopped is None
    s = summarise(rows)
    assert s["correct_rejection"] == {"n": 1, "rejected": 1, "rejected_without_filter": 0,
                                      "rate": 1.0}  # fmt: skip
    assert s["wrong_rejection"]["rejected"] == 1  # the fake LLM always cites art. 17


def test_run_stops_at_the_quota(scope: ScopeFilter) -> None:
    def quota(_: str) -> str:
        req = httpx.Request("POST", "https://llm")
        raise httpx.HTTPStatusError("429", request=req, response=httpx.Response(429, request=req))

    gen = AnswerGenerator(FakeLLM(quota), GenerationConfig(), lambda q, k: HITS)
    rows, stopped = run(load_scope_set(ROOT / "eval/golden/scope.yaml").items, gen)
    assert rows == [] and stopped is not None and "429" in stopped
