"""Static demo: resumable run, and what the published file may contain."""

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from mifid_compass.api.schemas import AskRequest, AskResponse, SourceText, Timings
from mifid_compass.demo.config import DemoQuestion, load_demo_config
from mifid_compass.demo.publish import (
    DemoData,
    DemoMetrics,
    PublishError,
    build_data,
    find_quote,
    read_metrics,
    shared_run,
)
from mifid_compass.demo.run import RawAnswer, RawAnswers, run
from mifid_compass.eval.scope import SCOPE_PATH, load_scope_set
from mifid_compass.generation.schema import Citation, GeneratedAnswer
from mifid_compass.ingest.manifest import load_manifest

CFG = load_demo_config()
MANIFEST = load_manifest(Path("data/manifest.yaml"))
METRICS = DemoMetrics(questions=23, faithfulness=1.0, answer_correctness=0.3,
                      false_abstention=0.2, scope_rejected=8, scope_questions=8)  # fmt: skip
CNMV_TEXT = " ".join(f"palabra{i}" for i in range(40))
TEXTS = {"mifid2-es": "Las empresas obtendrán la «información» necesaria.",
         "cnmv-faq-mifid2-es": CNMV_TEXT}  # fmt: skip


def _response(question: str, answer: str = "Sí [S1][S2].", model: str = "p:m") -> AskResponse:
    citations = [
        Citation(source_id=f"S{i}", doc_id=doc, unit_id="u", citation="1", title=doc,
                 layer="level_1", language="es", quote=text[:30])
        for i, (doc, text) in enumerate(TEXTS.items(), 1)
    ]  # fmt: skip
    sources = [
        SourceText(source_id=c.source_id, title=c.title, citation="1", layer="level_1",
                   language="es", text=TEXTS[c.doc_id])
        for c in citations
    ]  # fmt: skip
    return AskResponse(
        result=GeneratedAnswer(question=question, answer=answer, citations=citations,
                               prompt_version="answer-v2", model=model, source_count=2),
        sources=sources, timings=Timings(total_ms=1234, retrieval_ms=1, generation_ms=1),
    )  # fmt: skip


def _raw(answer: str = "Sí [S1][S2].") -> RawAnswers:
    now = datetime(2026, 12, 23, tzinfo=UTC)
    return RawAnswers(answers={q.id: RawAnswer(asked_at=now, response=_response(q.question, answer))
                               for q in CFG.questions})  # fmt: skip


def test_text_without_reuse_licence_is_never_published() -> None:
    data = build_data(CFG, _raw(), MANIFEST, METRICS)
    law, cnmv = data.examples[0].citations
    assert (
        law.text == TEXTS["mifid2-es"]
        and law.publisher == "EUR-Lex"
        and law.highlights == [(0, 30)]
    )
    assert cnmv.text is None and cnmv.quote == "" and cnmv.publisher is None
    assert cnmv.url and "cnmv.es" in cnmv.url
    assert "palabra1" not in data.model_dump_json()


def test_an_answer_copying_a_withheld_source_stops_the_export() -> None:
    with pytest.raises(PublishError, match="copies 40 words"):
        build_data(CFG, _raw(CNMV_TEXT), MANIFEST, METRICS)


def test_publish_needs_every_answer_from_one_setup() -> None:
    raw = _raw()
    first, second = CFG.questions[:2]
    raw.answers[first.id].response.result.model = "p:other"
    with pytest.raises(PublishError, match="different setups"):
        build_data(CFG, raw, MANIFEST, METRICS)
    del raw.answers[second.id]
    with pytest.raises(PublishError, match=second.id):
        build_data(CFG, raw, MANIFEST, METRICS)


def test_quote_is_found_only_if_literal() -> None:
    text = "Las empresas obtendrán la «información»\nnecesaria (art. 25) y la conservarán."
    [(start, end)] = find_quote('la "información"  necesaria', text)
    assert text[start:end] == "la «información»\nnecesaria"
    # shortened by the LLM: each fragment, in order
    assert len(find_quote("Las empresas obtendrán [...] la conservarán.", text)) == 2
    assert len(find_quote("Las empresas obtendrán\nnecesaria (art. 25)", text)) == 2
    assert find_quote("la conservarán... Las empresas", text) == []
    assert find_quote("información suficiente", text) == []
    assert find_quote("", text) == find_quote("...", text) == []


def test_shared_run() -> None:
    assert shared_run("uno dos tres cuatro", "cero dos tres cinco") == 2


def test_only_known_publishers_show_text() -> None:
    allowed = {s.id for s in MANIFEST.sources if CFG.publisher_of(s.id)}
    assert {s.id for s in MANIFEST.sources} - allowed == {"cnmv-faq-mifid2-es"}


def test_questions_are_not_in_the_scope_test_split() -> None:
    test = {i.question for i in load_scope_set(SCOPE_PATH).items if i.split == "test"}
    assert not test & {q.question for q in CFG.questions}


def test_metrics_come_from_the_reports() -> None:
    m = read_metrics(json.loads(CFG.metrics_report.read_text(encoding="utf-8")),
                     json.loads(CFG.scope_report.read_text(encoding="utf-8")))  # fmt: skip
    assert (m.questions, m.scope_rejected, m.scope_questions) == (23, 8, 8)


def test_run_saves_each_answer_and_resumes_after_a_quota(tmp_path: Path) -> None:
    questions = [DemoQuestion(id=i, topic="t", question=f"pregunta {i}") for i in ("a", "b")]
    path = tmp_path / "demo" / "raw.json"
    asked: list[str] = []
    quota = True

    def ask(request: AskRequest) -> AskResponse:
        asked.append(request.question)
        if quota and request.question.endswith("b"):
            req = httpx.Request("POST", "http://llm")
            raise httpx.HTTPStatusError("quota", request=req, response=httpx.Response(429))
        return _response(request.question)

    assert not run(questions, ask, path, "p:m", "answer-v2")
    assert set(RawAnswers.load(path).answers) == {"a"}
    quota = False
    assert run(questions, ask, path, "p:m", "answer-v2")
    assert asked == ["pregunta a", "pregunta b", "pregunta b"]
    # another model: everything is asked again
    assert run(questions, ask, path, "p:new", "answer-v2")
    assert len(asked) == 5


@pytest.mark.skipif(not CFG.site_data_path.exists(), reason="demo data not generated yet")
def test_committed_site_data_is_valid() -> None:
    data = DemoData.model_validate_json(CFG.site_data_path.read_text(encoding="utf-8"))
    assert [e.question for e in data.examples] == [q.question for q in CFG.questions]
    for c in (c for e in data.examples for c in e.citations):
        assert (c.text is None) == (c.publisher is None)
