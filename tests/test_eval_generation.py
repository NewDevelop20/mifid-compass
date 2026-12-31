"""Generation benchmark (Phase 6): cache, judge, metrics and runner with fake LLMs."""

import json
from pathlib import Path

import httpx
import pytest

from mifid_compass.chunking.structural import Chunk, ChunkRole
from mifid_compass.config import Settings
from mifid_compass.eval.compare import compare
from mifid_compass.eval.config import Bootstrap, load_eval_config
from mifid_compass.eval.generation import (
    EvalItem,
    GenEvalConfig,
    JudgeSettings,
    build_items,
    evaluate_item,
    load_gen_eval_config,
    only_items,
    report,
    run,
    table_row,
    write_report,
    write_table,
)
from mifid_compass.eval.generation_metrics import (
    answer_correctness,
    calibration,
    context_metrics,
    correctness_f1,
    cosine,
    label_metrics,
    strip_markers,
    support_metrics,
)
from mifid_compass.eval.judge import (
    ClaimVerdict,
    CorrectnessJudgement,
    Judge,
    SupportJudgement,
)
from mifid_compass.eval.schema import GoldenItem, GoldenSet, OutOfScopeItem, OutOfScopeSet
from mifid_compass.generation.answer import AnswerGenerator
from mifid_compass.generation.config import GenerationConfig
from mifid_compass.generation.context import Source
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import UnitKind
from mifid_compass.llm import Completion, FakeLLM
from mifid_compass.llm.cache import CachedLLM
from mifid_compass.retrieval.hybrid import Hit

ROOT = Path(__file__).resolve().parents[1]
EVAL_CFG = load_eval_config(ROOT / "configs/eval.yaml")
BOOT = Bootstrap(resamples=200, seed=1)


# --- cache ------------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.now += s


def test_cached_llm_persists_and_resumes(tmp_path: Path) -> None:
    path = tmp_path / "calls.jsonl"
    fake = FakeLLM(lambda p: f"answer to {p}")
    cached = CachedLLM(fake, path)
    assert cached.chat("q1").text == "answer to q1"
    assert cached.chat("q1").text == "answer to q1"
    assert len(fake.prompts) == 1 and (cached.hits, cached.misses) == (1, 1)
    assert cached.chat("q1", json_mode=True).text == "answer to q1"  # json_mode is in the key
    assert len(fake.prompts) == 2

    again = FakeLLM(lambda p: "different")
    resumed = CachedLLM(again, path)  # a new run reads the file: no new call
    assert len(resumed) == 2 and resumed.chat("q1").text == "answer to q1"
    assert again.prompts == []


def test_cached_llm_skips_truncated_and_paces_calls(tmp_path: Path) -> None:
    fake = FakeLLM(lambda p: "cut", finish_reason="length")
    clock = Clock()
    cached = CachedLLM(fake, tmp_path / "c.jsonl", min_interval_s=10, clock=clock,
                       sleep=clock.sleep)  # fmt: skip
    assert cached.chat("a").truncated
    assert cached.chat("a").truncated  # not cached: asked again
    assert len(fake.prompts) == 2 and not (tmp_path / "c.jsonl").exists()
    assert clock.slept == [10]  # the second real call waited for the interval


# --- judge ------------------------------------------------------------------------------------


def _src(i: int, doc: str = "mifid2-en", unit: str = "art-25", lang: str = "en",
         layer: str = "level_1") -> Source:  # fmt: skip
    return Source(id=f"S{i}", doc_id=doc, unit_id=unit, citation=f"Art. {i}", title=doc,
                  layer=layer, language=lang, text=f"text of source {i}")  # fmt: skip


def test_judge_support_normalises_ids_and_drops_unknown_sources() -> None:
    reply = {"claims": [{"claim": "a", "cited": ["[S1]"], "supported_by": ["S1", "S9"]},
                        {"claim": "b", "cited": [], "supported_by": []}]}  # fmt: skip
    llm = FakeLLM(lambda p: json.dumps(reply))
    j = Judge(llm).support("q", "a [S1]. b.", [_src(1), _src(2)])
    assert j.claims[0] == ClaimVerdict(claim="a", cited=["S1"], supported_by=["S1"])
    assert "[S2]" in llm.prompts[0] and "text of source 2" in llm.prompts[0]
    assert llm.json_modes == [True]


def test_judge_repairs_invalid_json_once() -> None:
    replies = iter(["not json", '{"TP": ["x"], "FP": [], "FN": ["y"]}'])
    llm = FakeLLM(lambda p: next(replies))
    j = Judge(llm).correctness("q", "answer", "reference")
    assert (j.tp, j.fp, j.fn) == (["x"], [], ["y"])
    assert "could not be parsed" in llm.prompts[1]


# --- metrics ----------------------------------------------------------------------------------


def test_support_metrics() -> None:
    j = SupportJudgement(claims=[
        ClaimVerdict(claim="a", cited=["S1", "S2"], supported_by=["S1"]),  # 1 of 2 cites good
        ClaimVerdict(claim="b", cited=["S3"], supported_by=[]),  # unsupported
        ClaimVerdict(claim="c", cited=[], supported_by=["S2"]),  # supported, uncited
    ])  # fmt: skip
    m = support_metrics(j)
    assert m["claims"] == 3 and m["gap_claims"] == 0
    assert m["faithfulness"] == pytest.approx(2 / 3)
    assert m["citation_precision"] == pytest.approx(1 / 3)  # pairs: (a,S1) ok, (a,S2), (b,S3)
    assert m["citation_recall"] == pytest.approx(1 / 3)  # only a is backed by its own cites
    assert support_metrics(SupportJudgement()) == {"claims": 0.0, "gap_claims": 0.0}
    with_gap = SupportJudgement(claims=[*j.claims, ClaimVerdict(claim="no info on X", gap=True)])
    assert support_metrics(with_gap) == {**m, "gap_claims": 1.0}  # gaps are not scored


def test_correctness_and_similarity() -> None:
    m = correctness_f1(CorrectnessJudgement(TP=["a", "b"], FP=["c"], FN=["d", "e", "f"]))
    assert m["correctness_f1"] == pytest.approx(2 / (2 + 0.5 * 4))
    assert m["statement_precision"] == pytest.approx(2 / 3)
    assert m["statement_recall"] == pytest.approx(2 / 5)
    assert correctness_f1(CorrectnessJudgement())["correctness_f1"] == 0.0
    assert answer_correctness(0.5, 1.0, 0.75) == pytest.approx(0.625)
    assert answer_correctness(0.5, None, 0.75) == 0.5
    assert cosine([1, 0], [1, 0]) == pytest.approx(1.0) and cosine([1, 0], [0, 0]) == 0.0
    assert strip_markers("Debe evaluar [S1][S2]. Y más [S3].") == "Debe evaluar. Y más."


def test_label_context_and_calibration() -> None:
    rel = {("mifid2", "art-25"), ("dr-2017-565", "art-54")}
    lm = label_metrics([("mifid2", "art-25"), ("ley-6-2023", "art-204"), ("mifid2", "art-25")],
                       rel)  # fmt: skip
    assert lm == {"label_citation_precision": 0.5, "label_cited": 1.0}
    assert label_metrics([], rel) == {}
    cm = context_metrics([("mifid2", "art-25"), ("ley-6-2023", "art-204")], ["es", "es"],
                         ["level_1", "national"], rel, ["level_1", "national"])  # fmt: skip
    assert cm["context_recall"] == 0.5 and cm["context_share_es"] == 1.0
    assert cm["context_share_national"] == 0.5
    cal = calibration([{"confidence": "high", "answer_correctness": 0.8},
                       {"confidence": "high", "answer_correctness": 0.2},
                       {"confidence": "medium", "answer_correctness": 0.6}], 0.5)  # fmt: skip
    assert cal["high"] == {"n": 2.0, "mean_correctness": 0.5, "share_correct": 0.5}
    assert "low" not in cal


# --- runner -----------------------------------------------------------------------------------


def _chunk(doc: str, unit: str, layer: Layer, lang: str) -> Chunk:
    return Chunk(chunk_id=f"{doc}:{unit}#0", role=ChunkRole.CHILD, parent_id=f"{doc}:{unit}",
                 doc_id=doc, unit_id=unit, unit_kind=UnitKind.ARTICLE, layer=layer,
                 language=lang, citation=f"{unit}", header=unit, body=f"body of {unit}",
                 tokens=5)  # fmt: skip


HITS = [Hit(chunk=_chunk("mifid2-es", "art-25", Layer.LEVEL_1, "es"), score=1.0),
        Hit(chunk=_chunk("ley-6-2023-es", "art-204", Layer.NATIONAL, "es"), score=0.9)]  # fmt: skip

ANSWER = json.dumps({"answer": "Debe evaluar la idoneidad [S1].",
                     "citations": [{"source": "S1", "quote": "x"}],
                     "confidence": "high", "abstained": False})  # fmt: skip
ABSTAIN = json.dumps({"answer": "No consta.", "citations": [], "confidence": "low",
                      "abstained": True})  # fmt: skip
SUPPORT = json.dumps({"claims": [{"claim": "evaluate suitability", "cited": ["S1"],
                                  "supported_by": ["S1"]}]})  # fmt: skip
CORRECT = json.dumps({"TP": ["suitability"], "FP": [], "FN": ["report"]})


def _generator(reply: str) -> AnswerGenerator:
    return AnswerGenerator(FakeLLM(lambda p: reply), GenerationConfig(),
                           lambda q, k: list(HITS))  # fmt: skip


def _judge() -> Judge:
    return Judge(FakeLLM(lambda p: SUPPORT if "SOURCES:" in p else CORRECT))


GOLDEN = EvalItem(id="esma:q-1", kind="golden", question="¿Idoneidad?", lang="es", group="esma",
                  reference="Firms must assess suitability and report.",
                  relevant=[("mifid2", "art-25")])  # fmt: skip
OOS = EvalItem(id="oos-reg-01", kind="oos", question="¿MiCA?", lang="es", group="reg")


def test_evaluate_item_answered_golden() -> None:
    cfg = GenEvalConfig()
    out = evaluate_item(GOLDEN, _generator(ANSWER), _judge(), cfg, EVAL_CFG.act_of,
                        similarity=lambda a, b: 1.0)  # fmt: skip
    m = out["metrics"]
    assert m["false_abstention"] == 0.0 and m["non_answer"] == 0.0 and m["context_recall"] == 1.0
    assert m["context_share_es"] == 1.0 and m["context_share_national"] == 0.5
    assert m["label_citation_precision"] == 1.0  # mifid2-es art-25 == act mifid2 art-25
    assert m["faithfulness"] == 1.0 and m["citation_precision"] == 1.0
    assert m["correctness_f1"] == pytest.approx(1 / 1.5)
    assert m["answer_correctness"] == pytest.approx(0.75 / 1.5 + 0.25)
    assert out["confidence"] == "high" and out["judge"]["FN"] == ["report"]


def test_cited_sources_only_are_shown_to_the_judge() -> None:
    judge_llm = FakeLLM(lambda p: SUPPORT if "SOURCES:" in p else CORRECT)
    evaluate_item(GOLDEN, _generator(ANSWER), Judge(judge_llm), GenEvalConfig(), EVAL_CFG.act_of)
    assert "body of art-25" in judge_llm.prompts[0] and "art-204" not in judge_llm.prompts[0]
    judge_all = FakeLLM(lambda p: SUPPORT if "SOURCES:" in p else CORRECT)
    cfg = GenEvalConfig(judge=JudgeSettings(faithfulness_context="all"))
    evaluate_item(GOLDEN, _generator(ANSWER), Judge(judge_all), cfg, EVAL_CFG.act_of)
    assert "body of art-204" in judge_all.prompts[0]
    assert "[S1]" not in judge_all.prompts[1].split("ANSWER:")[1].split("REFERENCE:")[0]


def test_abstentions_golden_and_out_of_scope() -> None:
    judge_llm = FakeLLM(lambda p: SUPPORT)
    golden = evaluate_item(GOLDEN, _generator(ABSTAIN), Judge(judge_llm), GenEvalConfig(),
                           EVAL_CFG.act_of)  # fmt: skip
    assert golden["metrics"]["false_abstention"] == 1.0
    assert golden["metrics"]["answer_correctness"] == 0.0
    assert "faithfulness" not in golden["metrics"] and judge_llm.prompts == []
    oos = evaluate_item(OOS, _generator(ABSTAIN), None, GenEvalConfig(), EVAL_CFG.act_of)
    assert oos["metrics"]["correct_abstention"] == 1.0
    answered = evaluate_item(OOS, _generator(ANSWER), None, GenEvalConfig(), EVAL_CFG.act_of)
    assert answered["metrics"]["correct_abstention"] == 0.0


class QuotaLLM:
    name = "quota"

    def chat(self, prompt: str, system: str | None = None, json_mode: bool = False) -> Completion:
        request = httpx.Request("POST", "https://example.test")
        raise httpx.HTTPStatusError("429", request=request,
                                    response=httpx.Response(429, request=request))  # fmt: skip

    def complete(self, prompt: str, system: str | None = None) -> str:
        return self.chat(prompt).text


def test_run_stops_at_quota_and_reports_partial(tmp_path: Path) -> None:
    cfg = GenEvalConfig(reports_dir=tmp_path / "gen", table_path=tmp_path / "t.md")
    gen = _generator(ANSWER)
    results, stopped = run([GOLDEN, OOS], gen, Judge(QuotaLLM()), cfg, EVAL_CFG)
    assert results == [] and stopped is not None and "429" in stopped
    rep = report("x", "dev", cfg, EVAL_CFG, GenerationConfig(), {}, gen.llm, None, results,
                 stopped, 1.0, 0)  # fmt: skip
    assert write_report(rep, cfg.reports_dir).name.endswith("_x.partial.json")


def test_run_report_table_and_paired_comparison(tmp_path: Path) -> None:
    cfg = GenEvalConfig(reports_dir=tmp_path / "gen", table_path=tmp_path / "t.md")
    reps = []
    for label, reply in (("a", ABSTAIN), ("b", ANSWER)):
        gen = _generator(reply)
        results, stopped = run([GOLDEN, OOS], gen, _judge(), cfg, EVAL_CFG)
        assert stopped is None and len(results) == 2
        rep = report(label, "dev", cfg, EVAL_CFG, GenerationConfig(), {"strategy": "s"},
                     gen.llm, _judge(), results, None, 1.0, 0)  # fmt: skip
        write_report(rep, cfg.reports_dir)
        reps.append(rep)
    b = reps[1]["summary"]
    assert b["counts"] == {"items": 2, "golden": 1, "oos": 1, "errors": 0, "judge_errors": 0,
                           "golden_answered": 1}  # fmt: skip
    assert b["oos"]["correct_abstention"]["mean"] == 0.0
    assert b["calibration"]["golden"]["high"]["n"] == 1.0
    assert b["calibration"]["oos_answered_confidence"] == {"high": 1}
    assert reps[0]["summary"]["oos"]["correct_abstention"]["mean"] == 1.0
    table = write_table(cfg.reports_dir, cfg.table_path).read_text(encoding="utf-8")
    assert table.count("\n| a |") == 1 and "| b | dev | es | answer-v1 |" in table
    assert table_row(reps[0]).count("|") == 18

    # faithfulness exists only in b: paired on the items that have it in both -> KeyError;
    # answer_correctness is defined for the golden item in both reports
    results, _ = compare(reps[0], reps[1], BOOT, ("answer_correctness",))
    assert results[0].n == 1 and results[0].diff > 0
    with pytest.raises(KeyError):
        compare(reps[0], reps[1], BOOT, ("faithfulness",))


def test_build_items_uses_spanish_questions_and_out_of_scope() -> None:
    g = GoldenSet(seed="s", items=[
        GoldenItem(id="esma:q-1", question="Q?", question_lang="en", question_es="¿P?",
                   reference_answer="R", source_doc="esma-qa", source_unit="q-1", section="1",
                   relevant=[{"act": "mifid2", "unit_id": "art-25"}]),  # type: ignore[list-item]
        GoldenItem(id="esma:q-2", question="Q2?", question_lang="en", reference_answer="R",
                   source_doc="esma-qa", source_unit="q-2", section="1",
                   relevant=[{"act": "mifid2", "unit_id": "art-24"}]),  # type: ignore[list-item]
        GoldenItem(id="esma:q-3", question="Q3?", question_lang="en", reference_answer="R",
                   source_doc="esma-qa", source_unit="q-3", section="1"),
    ])  # fmt: skip
    oos = OutOfScopeSet(items=[OutOfScopeItem(id="oos-mifid-01", question="¿X?", lang="es",
                                              reason="r")])  # fmt: skip
    items, skipped = build_items(g, oos, "es")
    assert [(i.id, i.question, i.group) for i in items] == [
        ("esma:q-1", "¿P?", "esma"), ("oos-mifid-01", "¿X?", "mifid")]  # fmt: skip
    assert skipped == 1
    items, skipped = build_items(g, None, "original")
    assert [i.question for i in items] == ["Q?", "Q2?"] and skipped == 0


def test_config_files_and_judge_settings() -> None:
    cfg = load_gen_eval_config(ROOT / "configs/generation_eval.yaml")
    assert cfg.questions == "es" and cfg.judge.faithfulness_context == "cited"
    assert Settings(_env_file=None).judge_settings() is None  # type: ignore[call-arg]
    s = Settings(_env_file=None, judge_provider="openai_compatible",  # type: ignore[call-arg]
                 judge_base_url="https://api.groq.com/openai/v1", judge_api_key="k",
                 judge_model="openai/gpt-oss-120b")  # fmt: skip
    j = s.judge_settings()
    assert j is not None and j.llm_provider == "openai_compatible"
    assert j.llm_model == "openai/gpt-oss-120b" and j.llm_max_tokens == 4096
    assert s.llm_model == "qwen2.5:7b-instruct"  # the generator is untouched


def test_main_end_to_end_with_fakes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI wiring: golden split, leakage guard, cached generator + judge, report, table."""
    from mifid_compass.chunking.structural import ChunkingConfig
    from mifid_compass.eval import generation as gen_mod
    from mifid_compass.eval.golden import load_golden
    from mifid_compass.generation import pipeline as pipe_mod
    from mifid_compass.index import store
    from mifid_compass.index.build import build_index
    from mifid_compass.index.docstore import DocStore
    from mifid_compass.index.embedder import HashingEmbedder
    from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph

    client = store.connect(None, ":memory:")
    doc = LegalDocument(doc_id="mifid2-es", title="MiFID II", layer=Layer.LEVEL_1,
                        language="es", units=[LegalUnit(
                            unit_id="art-25", kind=UnitKind.ARTICLE, number="25",
                            heading="Artículo 25", title="Evaluación de la idoneidad",
                            paragraphs=[Paragraph(text="La empresa obtendrá la información.")])])  # fmt: skip
    build_index([doc], HashingEmbedder(dim=32), client, DocStore(":memory:"), "c",
                ChunkingConfig(max_tokens=60, min_tokens=1))  # fmt: skip
    emb = HashingEmbedder(dim=32)

    def fake_pipeline(settings: Settings, rcfg: object, llm: object = None,
                      collection: str | None = None) -> pipe_mod.Pipeline:  # fmt: skip
        return pipe_mod.Pipeline(client, "c", lambda q, k: list(HITS), emb, {})

    def fake_llm(settings: Settings) -> FakeLLM:
        if settings.llm_model == "judge-model":
            llm = FakeLLM(lambda p: SUPPORT if "SOURCES:" in p else CORRECT)
            llm.name = "judge:judge-model"
            return llm
        return FakeLLM(lambda p: ANSWER)

    monkeypatch.setattr(pipe_mod, "build_pipeline", fake_pipeline)
    monkeypatch.setattr(gen_mod, "get_llm", fake_llm)
    # in the public repository the CNMV questions come from the parsed document (ADR 0020)
    golden = load_golden(ROOT / "eval/golden/golden.yaml")
    assert golden is not None
    cnmv = [i for i in golden.items if i.source_doc == "cnmv-faq-mifid2-es"]
    faq = LegalDocument(doc_id="cnmv-faq-mifid2-es", title="FAQ", layer=Layer.LEVEL_3_QA,
                        language="es", units=[LegalUnit(
                            unit_id=i.source_unit, kind=UnitKind.QA, heading=i.source_unit,
                            title=f"¿Pregunta {i.source_unit}?",
                            paragraphs=[Paragraph(text="Respuesta.")]) for i in cnmv])  # fmt: skip
    (tmp_path / "processed").mkdir()
    (tmp_path / "processed" / f"{faq.doc_id}.json").write_text(
        faq.model_dump_json(), encoding="utf-8")  # fmt: skip
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("MIFID_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MIFID_JUDGE_PROVIDER", "ollama")
    monkeypatch.setenv("MIFID_JUDGE_MODEL", "judge-model")
    cfg_path = tmp_path / "ge.yaml"
    cfg_path.write_text(
        f"reports_dir: {tmp_path / 'gen'}\ntable_path: {tmp_path / 't.md'}\n"
        f"cache_path: {tmp_path / 'calls.jsonl'}\ngenerator_min_interval_s: 0\n"
        "judge: {min_interval_s: 0}\n", encoding="utf-8")  # fmt: skip
    args = ["--label", "e2e", "--config", str(cfg_path), "--no-similarity"]
    assert gen_mod.main([*args, "--limit", "2"]) == 0
    assert list((tmp_path / "gen").glob("*_e2e.partial.json")) and not (tmp_path / "t.md").exists()
    assert gen_mod.main(args) == 0
    rep = json.loads(next((tmp_path / "gen").glob("*_e2e.json")).read_text(encoding="utf-8"))
    counts = rep["summary"]["counts"]
    assert counts["golden"] == 43 and counts["oos"] == 12 and counts["errors"] == 0
    assert rep["config"]["judge"] == "judge:judge-model" and rep["config"]["questions"] == "es"
    assert "| e2e | dev | es |" in (tmp_path / "t.md").read_text(encoding="utf-8")
    lines = (tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) >= 3  # distinct prompts cached once each


def test_gap_only_answer_counts_as_non_answer() -> None:
    gap = json.dumps({"claims": [{"claim": "the sources do not settle X", "gap": True,
                                  "cited": [], "supported_by": []}]})  # fmt: skip
    judge = Judge(FakeLLM(lambda p: gap if "SOURCES:" in p else CORRECT))
    out = evaluate_item(GOLDEN, _generator(ANSWER), judge, GenEvalConfig(), EVAL_CFG.act_of)
    m = out["metrics"]
    assert m["false_abstention"] == 0.0 and m["non_answer"] == 1.0
    assert m["claims"] == 0 and "faithfulness" not in m


def test_only_items_keeps_the_asked_ones_and_rejects_unknown_ids() -> None:
    def item(id_: str) -> GoldenItem:
        return GoldenItem(id=id_, question="?", question_lang="es", reference_answer="r",
                          source_doc="d", source_unit="u", section="1")  # fmt: skip

    golden = GoldenSet(seed="s", items=[item("a"), item("b"), item("c")])
    assert [g.id for g in only_items(golden, ["c", "a"]).items] == ["a", "c"]
    with pytest.raises(ValueError, match="not in this split: x"):
        only_items(golden, ["a", "x"])
