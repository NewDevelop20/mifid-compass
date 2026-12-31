"""Cited answer generation with a fake LLM (no network, no index)."""

import json
from pathlib import Path

import pytest

from mifid_compass.chunking.structural import Chunk, ChunkRole
from mifid_compass.generation.answer import AnswerGenerator, AnswerParseError, parse_llm_answer
from mifid_compass.generation.ask import format_answer
from mifid_compass.generation.config import (
    ContextConfig,
    ContextMode,
    GenerationConfig,
    load_generation_config,
)
from mifid_compass.generation.context import build_sources, render_sources
from mifid_compass.generation.prompts import PROMPT_VERSION, SYSTEM
from mifid_compass.generation.schema import Confidence
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import UnitKind
from mifid_compass.llm import FakeLLM, LLMTruncatedError
from mifid_compass.retrieval.hybrid import Hit

ROOT = Path(__file__).resolve().parents[1]
QUESTION = "¿Qué información debe obtener la empresa para evaluar la idoneidad?"


def _chunk(doc: str, unit: str, citation: str, body: str, layer: Layer = Layer.LEVEL_1,
           role: ChunkRole = ChunkRole.CHILD, n: int = 0, lang: str = "en") -> Chunk:  # fmt: skip
    is_child = role is ChunkRole.CHILD
    return Chunk(chunk_id=f"{doc}:{unit}#{n}" if is_child else f"{doc}:{unit}", role=role,
                 parent_id=f"{doc}:{unit}" if is_child else None, doc_id=doc, unit_id=unit,
                 unit_kind=UnitKind.ARTICLE, layer=layer, language=lang, citation=citation,
                 header=f"{doc} {unit}", body=body, tokens=len(body) // 4)  # fmt: skip


def _hit(doc: str, unit: str, citation: str, body: str, layer: Layer = Layer.LEVEL_1,
         n: int = 0, parent_body: str | None = None) -> Hit:  # fmt: skip
    parent = None
    if parent_body is not None:
        parent = _chunk(doc, unit, citation.rsplit(".", 1)[0], parent_body, layer, ChunkRole.PARENT)
    return Hit(chunk=_chunk(doc, unit, citation, body, layer, n=n), score=1.0, parent=parent)


HITS = [
    _hit("mifid2", "art-25", "Art. 25.2", "obtain the necessary information", n=0,
         parent_body="1. ... 2. obtain the necessary information ... 6. report"),
    _hit("mifid2", "art-25", "Art. 25.6", "provide a report", n=1),
    _hit("reg565", "art-54", "Art. 54.2", "knowledge and experience, financial situation"),
    _hit("esma_qa", "qa-2-5", "Q&A 2.5", "firms should not rely on self-assessment",
         layer=Layer.LEVEL_3_QA),
]  # fmt: skip
TITLES = {"mifid2": "Directive 2014/65/EU (MiFID II)", "reg565": "Delegated Regulation 2017/565"}


def _reply(**over: object) -> str:
    body: dict[str, object] = {
        "answer": "Debe obtener información sobre conocimientos y experiencia [S1][S2].",
        "citations": [{"source": "S1", "quote": "obtain the necessary information"},
                      {"source": "S2", "quote": "knowledge and experience"}],
        "confidence": "high",
        "abstained": False,
    }  # fmt: skip
    body.update(over)
    return json.dumps(body, ensure_ascii=False)


def _gen(llm: FakeLLM, **cfg: object) -> AnswerGenerator:
    return AnswerGenerator(llm, GenerationConfig.model_validate(cfg), titles=TITLES)


# --- configuration ---------------------------------------------------------------------------


def test_repo_config_loads() -> None:
    cfg = load_generation_config(ROOT / "configs" / "generation.yaml")
    assert cfg.context.mode is ContextMode.CHILDREN and cfg.json_mode
    assert load_generation_config(None) == GenerationConfig()


# --- context ---------------------------------------------------------------------------------


def test_sources_group_children_by_unit_with_canonical_citations() -> None:
    sources = build_sources(HITS, ContextConfig(), TITLES)
    assert [s.id for s in sources] == ["S1", "S2", "S3"]
    s1 = sources[0]
    assert (s1.doc_id, s1.unit_id, s1.citation) == ("mifid2", "art-25", "Art. 25.2; Art. 25.6")
    assert s1.title == "Directive 2014/65/EU (MiFID II)"
    assert "obtain the necessary information" in s1.text and "provide a report" in s1.text
    assert sources[2].title == "esma_qa"  # no manifest title, no regulation: the doc id
    rendered = render_sources(sources)
    assert "[S3] esma_qa · Q&A 2.5 (layer: level_3_qa, language: en)" in rendered


def test_parents_mode_uses_the_whole_unit() -> None:
    sources = build_sources(HITS, ContextConfig(mode=ContextMode.PARENTS), TITLES)
    assert sources[0].citation == "Art. 25" and sources[0].text.endswith("6. report")
    assert sources[1].citation == "Art. 54.2"  # no parent attached: falls back to children


def test_context_budget_and_max_sources() -> None:
    long = _hit("big", "art-1", "Art. 1", "x" * 4000)  # ~1000 tokens
    small = _hit("small", "art-2", "Art. 2", "short text")
    sources = build_sources([long, small], ContextConfig(max_tokens=100))
    assert len(sources[0].text) < 500 and sources[0].text.endswith("[...]")  # first: cut
    assert [s.doc_id for s in sources] == ["big"]  # budget spent
    sources = build_sources([small, long, small], ContextConfig(max_tokens=100))
    assert [s.doc_id for s in sources] == ["small"]  # a later unit over budget is skipped
    assert len(build_sources(HITS, ContextConfig(max_sources=2))) == 2


# --- parsing ---------------------------------------------------------------------------------


def test_parse_tolerates_fences_and_surrounding_text() -> None:
    raw = parse_llm_answer(f"Aquí tienes:\n```json\n{_reply()}\n```")
    assert raw.confidence is Confidence.HIGH and len(raw.citations) == 2
    with pytest.raises(AnswerParseError):
        parse_llm_answer("no JSON here")
    with pytest.raises(AnswerParseError):
        parse_llm_answer('{"citations": []}')  # "answer" is required


# --- generation ------------------------------------------------------------------------------


def test_cited_answer_is_resolved_to_canonical_citations() -> None:
    llm = FakeLLM(lambda _: _reply())
    result = _gen(llm).answer_from_hits(QUESTION, HITS)
    assert not result.abstained and result.confidence is Confidence.HIGH
    assert [(c.source_id, c.doc_id, c.citation) for c in result.citations] == [
        ("S1", "mifid2", "Art. 25.2; Art. 25.6"), ("S2", "reg565", "Art. 54.2")]  # fmt: skip
    assert result.citations[0].label == "Directive 2014/65/EU (MiFID II), Art. 25.2; Art. 25.6"
    assert result.prompt_version == PROMPT_VERSION and result.model == "fake"
    assert result.source_count == 3 and not result.warnings
    prompt = llm.prompts[0]
    assert QUESTION in prompt and "[S1] Directive 2014/65/EU (MiFID II) · Art. 25.2" in prompt
    assert llm.json_modes == [True]
    assert "JSON" in SYSTEM and "[S2]" in SYSTEM


def test_inline_markers_count_as_citations() -> None:
    reply = _reply(answer="Ver [S3].", citations=[])
    result = _gen(FakeLLM(lambda _: reply)).answer_from_hits(QUESTION, HITS)
    assert [c.source_id for c in result.citations] == ["S3"]
    assert result.confidence is Confidence.MEDIUM  # only Q&As: capped


def test_invalid_ids_are_dropped_and_cap_confidence() -> None:
    reply = _reply(answer="Algo [S1] y otra cosa [S9].",
                   citations=[{"source": "S1"}, {"source": "[S9]"}])  # fmt: skip
    result = _gen(FakeLLM(lambda _: reply)).answer_from_hits(QUESTION, HITS)
    assert result.invalid_citations == ["S9"] and "[S9]" not in result.answer
    assert [c.source_id for c in result.citations] == ["S1"]
    assert result.confidence is Confidence.MEDIUM
    assert any("invalid_citations_dropped" in w for w in result.warnings)


def test_answer_without_inline_markers_is_capped() -> None:
    reply = _reply(answer="Debe obtener información.")
    result = _gen(FakeLLM(lambda _: reply)).answer_from_hits(QUESTION, HITS)
    assert result.confidence is Confidence.MEDIUM
    assert "no_inline_citation_markers" in result.warnings


def test_no_hits_abstains_without_calling_the_llm() -> None:
    llm = FakeLLM(lambda _: _reply())
    result = _gen(llm).answer_from_hits(QUESTION, [])
    assert result.abstained and result.abstention_reason == "no_context"
    assert result.answer == GenerationConfig().abstention_message
    assert llm.prompts == [] and result.confidence is Confidence.LOW


def test_llm_abstention_keeps_its_explanation() -> None:
    reply = _reply(answer="Las fuentes no tratan los incentivos.", citations=[],
                   confidence="medium", abstained=True)  # fmt: skip
    result = _gen(FakeLLM(lambda _: reply)).answer_from_hits(QUESTION, HITS)
    assert result.abstained and result.abstention_reason == "llm"
    assert result.answer == "Las fuentes no tratan los incentivos."
    assert result.confidence is Confidence.LOW


def test_cite_or_abstain() -> None:
    reply = _reply(answer="La respuesta es sí [S7].", citations=[{"source": "S7"}])
    result = _gen(FakeLLM(lambda _: reply)).answer_from_hits(QUESTION, HITS)
    assert result.abstained and result.abstention_reason == "no_valid_citations"
    assert result.answer == GenerationConfig().abstention_message
    assert result.citations == [] and result.invalid_citations == ["S7"]


def test_truncated_answer_raises() -> None:
    llm = FakeLLM(lambda _: '{"answer": "Debe obtener', finish_reason="length")
    with pytest.raises(LLMTruncatedError, match="MIFID_LLM_MAX_TOKENS"):
        _gen(llm).answer_from_hits(QUESTION, HITS)
    assert len(llm.prompts) == 1  # no repair turn: a longer reply would be cut again


def test_invalid_json_gets_one_repair_turn() -> None:
    replies = ["Claro, la empresa debe...", _reply()]
    llm = FakeLLM(lambda _: replies.pop(0))
    result = _gen(llm).answer_from_hits(QUESTION, HITS)
    assert not result.abstained and result.warnings == ["json_repaired_after_1_retries"]
    assert "could not be parsed" in llm.prompts[1] and QUESTION in llm.prompts[1]


def test_invalid_json_after_repairs_raises() -> None:
    llm = FakeLLM(lambda _: "not json")
    with pytest.raises(AnswerParseError, match="after 2 attempt"):
        _gen(llm).answer_from_hits(QUESTION, HITS)
    with pytest.raises(AnswerParseError, match="after 1 attempt"):
        _gen(FakeLLM(lambda _: "x"), repair_attempts=0).answer_from_hits(QUESTION, HITS)


def test_answer_uses_the_retriever_with_config_k() -> None:
    seen: list[tuple[str, int]] = []

    def retriever(q: str, k: int) -> list[Hit]:
        seen.append((q, k))
        return HITS

    gen = AnswerGenerator(FakeLLM(lambda _: _reply()), GenerationConfig(k=7), retriever)
    assert not gen.answer(QUESTION).abstained
    assert seen == [(QUESTION, 7)] and [s.id for s in gen.last_sources] == ["S1", "S2", "S3"]
    with pytest.raises(ValueError, match="retriever"):
        AnswerGenerator(FakeLLM()).answer(QUESTION)


def test_cli_format() -> None:
    result = _gen(FakeLLM(lambda _: _reply())).answer_from_hits(QUESTION, HITS)
    text = format_answer(result)
    assert "Fuentes:" in text and "[S2] Delegated Regulation 2017/565, Art. 54.2" in text
    assert "«knowledge and experience»" in text and "confianza: high" in text


def test_retrieval_depth_leaves_room_for_max_sources_units() -> None:
    # a unit brings several chunks: 10 chunks were only 4 sources in the first Gemini run
    cfg = load_generation_config(ROOT / "configs" / "generation.yaml")
    assert cfg.k >= 5 * cfg.context.max_sources


def test_prompt_versions_are_selectable() -> None:
    from mifid_compass.generation.prompts import PROMPTS, system_prompt

    assert set(PROMPTS) >= {"answer-v1", "answer-v2"}
    assert system_prompt("answer-v1") == SYSTEM  # v1 text unchanged: cached runs still hit
    with pytest.raises(ValueError, match="unknown prompt_version"):
        GenerationConfig(prompt_version="answer-v9")
    cfg = load_generation_config(ROOT / "configs/experiments/generation-prompt-v2.yaml")
    assert cfg.prompt_version == "answer-v2"
    assert load_generation_config(ROOT / "configs/generation.yaml").prompt_version == "answer-v2"
    v1 = load_generation_config(ROOT / "configs/experiments/generation-prompt-v1.yaml")
    assert v1.prompt_version == "answer-v1"
    llm = FakeLLM(lambda p: _reply())
    systems: list[str | None] = []
    chat = llm.chat

    def spy(prompt: str, system: str | None = None, json_mode: bool = False):  # type: ignore[no-untyped-def]
        systems.append(system)
        return chat(prompt, system, json_mode)

    llm.chat = spy  # type: ignore[method-assign]
    result = AnswerGenerator(llm, cfg).answer_from_hits(QUESTION, HITS)
    assert result.prompt_version == "answer-v2" and systems == [system_prompt("answer-v2")]
    assert "out of scope" in systems[0] and "do NOT abstain" in systems[0]


def test_v3_statements_get_their_markers() -> None:
    cfg = load_generation_config(ROOT / "configs/experiments/generation-prompt-v3.yaml")
    assert cfg.prompt_version == "answer-v3"
    reply = json.dumps({
        "statements": [
            {"text": "Debe obtener información [S1].", "sources": ["S1", "[S2]", "S1"]},
            {"text": "Inventado.", "sources": ["S99"]},
            {"text": "Las fuentes no fijan el plazo.", "sources": []},
        ],
        "confidence": "high",
    })  # fmt: skip
    llm = FakeLLM(lambda p: reply)
    result = AnswerGenerator(llm, cfg).answer_from_hits(QUESTION, HITS)
    assert result.answer.startswith("Debe obtener información. [S1][S2] Inventado.")
    assert result.answer.endswith("Las fuentes no fijan el plazo.")
    assert [c.source_id for c in result.citations] == ["S1", "S2"]
    assert result.invalid_citations == ["S99"] and result.confidence is Confidence.MEDIUM


@pytest.mark.parametrize("abstained", [True, False])
def test_only_an_abstention_can_have_no_statements(abstained: bool) -> None:
    cfg = load_generation_config(ROOT / "configs/experiments/generation-prompt-v4.yaml")
    assert cfg.prompt_version == "answer-v4"
    reply = json.dumps({"statements": [], "confidence": "high", "abstained": abstained})
    generator = AnswerGenerator(FakeLLM(lambda p: reply), cfg)
    if abstained:
        result = generator.answer_from_hits(QUESTION, HITS)
        assert result.abstained and result.answer == cfg.abstention_message
    else:
        with pytest.raises(AnswerParseError, match="at least one statement"):
            generator.answer_from_hits(QUESTION, HITS)


@pytest.mark.parametrize("version", ["answer-v3", "answer-v4"])
def test_statement_prompts_change_only_the_citation_rules_of_v2(version: str) -> None:
    from mifid_compass.generation.prompts import PROMPTS

    v2, v3 = PROMPTS["answer-v2"], PROMPTS[version]
    assert v3.split("Rules:")[0] == v2.split("Rules:")[0]
    for rule in ("1. Answer ONLY", "3. Prefer legal", "4. Abstain", "6. Write the whole"):
        assert rule in v3
    assert "[S<n>]" not in v3 and "S2]" not in v3
