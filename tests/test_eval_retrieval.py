"""Retrieval evaluator end to end: HashingEmbedder + in-memory Qdrant."""

import json
from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from mifid_compass.chunking.structural import ChunkingConfig
from mifid_compass.eval.config import EvalConfig
from mifid_compass.eval.retrieval import (
    LeakageError,
    check_no_leakage,
    evaluate,
    find_leaked_units,
    write_ablation,
    write_report,
)
from mifid_compass.eval.schema import GoldenItem, GoldenSet, Holdout, RelevantUnit
from mifid_compass.index import store
from mifid_compass.index.build import Chunker, build_index
from mifid_compass.index.docstore import DocStore
from mifid_compass.index.embedder import HashingEmbedder
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph, UnitKind
from mifid_compass.retrieval.hybrid import SearchMode


def art(unit_id: str, text: str) -> LegalUnit:
    return LegalUnit(unit_id=unit_id, kind=UnitKind.ARTICLE, number=unit_id[4:],
                     heading=f"Article {unit_id[4:]}", paragraphs=[Paragraph(text=text)])  # fmt: skip


def qa(unit_id: str, q: str, a: str) -> LegalUnit:
    return LegalUnit(unit_id=unit_id, kind=UnitKind.QA, number=unit_id[2:], heading=q, title=q,
                     paragraphs=[Paragraph(text=a)])  # fmt: skip


MIFID_EN = LegalDocument(doc_id="mifid2-en", title="MiFID II", layer=Layer.LEVEL_1, language="en", units=[
    art("art-24", "inducements fees commissions paid by third parties independent advice"),
    art("art-25", "suitability assessment knowledge experience financial situation objectives"),
    art("art-27", "best execution sufficient steps execution venues price costs speed"),
])  # fmt: skip
MIFID_ES = LegalDocument(doc_id="mifid2-es", title="MiFID II", layer=Layer.LEVEL_1, language="es", units=[
    art("art-25", "evaluación idoneidad conocimientos experiencia situación financiera objetivos"),
])  # fmt: skip
ESMA_QA = LegalDocument(doc_id="esma-qa", title="ESMA", layer=Layer.LEVEL_3_QA, language="en", units=[
    qa("q-1.1", "What is best execution?", "heldout answer about sufficient steps"),
    qa("q-2.1", "Suitability?", "heldout answer suitability knowledge"),
    qa("q-3.1", "Other question?", "indexed answer about something else"),
])  # fmt: skip
DOCS = [MIFID_EN, MIFID_ES, ESMA_QA]
HOLDOUT = Holdout(seed="s", fraction=0.25, units={"esma-qa": ["q-1.1", "q-2.1"]})


def item(uid: str, question: str, relevant: list[str], lang: str = "en",
         question_es: str | None = None, source: str = "esma-qa") -> GoldenItem:  # fmt: skip
    return GoldenItem(
        id=f"{source}:{uid}", question=question, question_lang=lang, question_es=question_es,
        reference_answer="a", source_doc=source, source_unit=uid, section=uid[2],
        relevant=[RelevantUnit(act="mifid2", unit_id=u) for u in relevant], reviewed=True,
    )  # fmt: skip


GOLDEN = GoldenSet(seed="s", items=[
    item("q-1.1", "best execution sufficient steps execution venues", ["art-27"]),
    item("q-2.1", "suitability assessment knowledge experience", ["art-25"],
         question_es="evaluación de la idoneidad conocimientos experiencia"),
    item("q-9.9", "question without relevant units", []),  # skipped by the retrieval metrics
    item("q-3.4", "¿incentivos comisiones pagadas por terceros?", ["art-24"], lang="es", source="cnmv"),
])  # fmt: skip


def make_cfg(tmp_path: Path) -> EvalConfig:
    return EvalConfig.model_validate({
        "seed": "s", "holdout_fraction": 0.25, "min_per_section": 1, "holdout_sources": ["esma-qa"],
        "holdout_path": str(tmp_path / "h.yaml"), "golden_path": str(tmp_path / "g.yaml"),
        "out_of_scope_path": str(tmp_path / "o.yaml"), "reports_dir": str(tmp_path / "reports"),
        "k_values": [1, 3, 5, 10], "retrieve_depth": 10,
        "acts": {"mifid2": {"doc_ids": ["mifid2-en", "mifid2-es"], "aliases": ["MiFID II"]}},
    })  # fmt: skip


def build(holdout: Holdout | None, chunker: Chunker = "structural") -> QdrantClient:
    client = store.connect(None, ":memory:")
    build_index(DOCS, HashingEmbedder(), client, DocStore(":memory:"), "c",
                ChunkingConfig(max_tokens=60, min_tokens=5), holdout=holdout, chunker=chunker)  # fmt: skip
    return client


# --- leakage guard ----------------------------------------------------------------------------


def test_guard_passes_on_an_index_built_with_the_holdout() -> None:
    client = build(HOLDOUT)
    assert find_leaked_units(client, "c", HOLDOUT) == []
    check_no_leakage(client, "c", HOLDOUT)


def test_guard_fails_if_a_held_out_unit_is_indexed(tmp_path: Path) -> None:
    client = build(None)  # as with `index.build --no-holdout`
    assert find_leaked_units(client, "c", HOLDOUT) == ["esma-qa:q-1.1", "esma-qa:q-2.1"]
    with pytest.raises(LeakageError, match="2 held-out units"):
        evaluate(client, "c", HashingEmbedder(), GOLDEN, HOLDOUT, make_cfg(tmp_path))


# --- end to end -------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", list(SearchMode))
@pytest.mark.parametrize("chunker", ["structural", "fixed"])
def test_evaluate_end_to_end(tmp_path: Path, mode: SearchMode, chunker: Chunker) -> None:
    client = build(HOLDOUT, chunker)
    report = evaluate(client, "c", HashingEmbedder(), GOLDEN, HOLDOUT, make_cfg(tmp_path),
                      mode=mode, label="t")  # fmt: skip
    cfg = report["config"]
    assert cfg["chunker"] == chunker and cfg["mode"] == mode.value
    assert cfg["items_evaluated"] == 3 and cfg["items_without_relevant"] == 1
    agg = report["aggregate"]
    assert agg["n"] == 3
    assert {"recall@1", "recall@10", "hit@5", "ndcg@10", "mrr"} <= set(agg)
    assert 0.0 <= agg["mrr"] <= 1.0
    assert set(report["by_source"]) == {"esma", "cnmv"} and report["by_source"]["esma"]["n"] == 2
    assert set(report["by_lang"]) == {"en", "es"}
    first = report["items"][0]
    assert first["id"] == "esma-qa:q-1.1" and first["relevant"] == ["mifid2:art-27"]
    assert len(first["top10"]) <= 10 and len(first["top10"]) == len(set(first["top10"]))
    if chunker == "structural" and mode is not SearchMode.SPARSE:
        # bag-of-words embeddings: each question shares its words with the target article
        assert first["first_hit_rank"] == 1 and agg["hit@1"] == 1.0


def test_language_versions_count_as_the_same_act(tmp_path: Path) -> None:
    client = build(HOLDOUT)
    report = evaluate(client, "c", HashingEmbedder(), GOLDEN, HOLDOUT, make_cfg(tmp_path),
                      questions="es", label="es")  # fmt: skip
    by_id = {i["id"]: i for i in report["items"]}
    q21 = by_id["esma-qa:q-2.1"]
    assert q21["question"] == "evaluación de la idoneidad conocimientos experiencia"
    assert q21["lang"] == "es"
    # the Spanish article (doc mifid2-es) is the hit, and it counts as mifid2:art-25
    assert q21["top10"][0] == "mifid2:art-25" and q21["first_hit_rank"] == 1
    assert set(report["by_lang"]) == {"es"}
    assert report["config"]["items_skipped_no_question"] == 1  # q-1.1 has no question_es


def test_limit(tmp_path: Path) -> None:
    client = build(HOLDOUT)
    report = evaluate(client, "c", HashingEmbedder(), GOLDEN, HOLDOUT, make_cfg(tmp_path), limit=1)
    assert report["aggregate"]["n"] == 1 and len(report["items"]) == 1


def test_report_and_ablation_table(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    client = build(HOLDOUT)
    report = evaluate(client, "c", HashingEmbedder(), GOLDEN, HOLDOUT, cfg, label="baseline",
                      split="dev")  # fmt: skip
    path = write_report(report, cfg.reports_dir)
    assert path.name == f"{report['date'][:10]}_baseline.json"
    assert json.loads(path.read_text(encoding="utf-8"))["aggregate"] == report["aggregate"]
    assert report["config"]["split"] == "dev"
    lo, hi = report["ci"]["aggregate"]["mrr"]
    assert lo <= report["aggregate"]["mrr"] <= hi
    assert set(report["ci"]["by_source"]) == {"esma", "cnmv"}

    # an older report (no split, no stored intervals) gets them computed for the table
    old = {**report, "label": "phase3", "date": "2026-01-01T00:00:00+00:00",
           "config": {k: v for k, v in report["config"].items() if k != "split"}}  # fmt: skip
    del old["ci"]
    write_report(old, cfg.reports_dir)
    table = write_ablation(cfg.reports_dir, cfg.bootstrap)
    write_ablation(cfg.reports_dir, cfg.bootstrap)  # idempotent
    lines = table.read_text(encoding="utf-8").splitlines()
    header = (
        "| label | split | chunker | mode | strategy | n | R@5 | R@10 | MRR | nDCG@10 | p50 ms "
        "| fecha |"
    )
    assert lines.count(header) == 1
    rows = [ln for ln in lines if ln.startswith(("| baseline", "| phase3"))]
    assert [r.split(" | ")[0] for r in rows] == ["| phase3", "| baseline"]  # by date
    cells = [c.strip() for c in rows[1].strip("|").split("|")]
    assert cells[:6] == ["baseline", "dev", "structural", "hybrid", "baseline", "3"]
    mean = f"{report['aggregate']['recall@5']:.3f}".replace(".", ",")
    assert cells[6].startswith(mean + " [") and cells[6].endswith("]")
    assert cells[10].isdigit()  # p50 latency in ms
    assert [c.strip() for c in rows[0].strip("|").split("|")][1] == "all"
    assert rows[0].split(" | ")[6] == rows[1].split(" | ")[6]  # same items, same interval


def test_ablation_table_keeps_published_rows_without_a_local_report(tmp_path: Path) -> None:
    """The JSON reports are gitignored: a run on another machine must not drop rows."""
    cfg = make_cfg(tmp_path)
    report = evaluate(build(HOLDOUT), "c", HashingEmbedder(), GOLDEN, HOLDOUT, cfg,
                      label="published", split="dev")  # fmt: skip
    published = {**report, "date": "2026-01-01T00:00:00+00:00"}
    json_path = write_report(published, cfg.reports_dir)
    table = write_ablation(cfg.reports_dir, cfg.bootstrap)
    (row,) = [ln for ln in table.read_text(encoding="utf-8").splitlines() if "published" in ln]
    json_path.unlink()  # another machine: only the table comes with git

    write_report({**report, "label": "new", "date": "2026-02-01T00:00:00+00:00"}, cfg.reports_dir)
    write_ablation(cfg.reports_dir, cfg.bootstrap)
    lines = write_ablation(cfg.reports_dir, cfg.bootstrap).read_text(encoding="utf-8").splitlines()
    assert lines.count(row) == 1  # kept as published...
    assert [ln.split(" | ")[0] for ln in lines if ln.startswith(("| published", "| new"))] == [
        "| published", "| new",
    ]  # fmt: skip

    # ...a report with the same label and date updates its row instead of adding another
    write_report({**published, "latency_ms": {"p50": 4321.0}}, cfg.reports_dir)
    write_ablation(cfg.reports_dir, cfg.bootstrap)
    rows = [ln for ln in table.read_text(encoding="utf-8").splitlines() if "| published" in ln]
    assert len(rows) == 1 and "| 4321 |" in rows[0]


def test_ablation_table_with_other_columns_is_not_overwritten(tmp_path: Path) -> None:
    table = tmp_path / "retrieval_ablation.md"
    old = "| label | MRR |\n|---|---|\n| a | 0,1 |\n"
    table.write_text(old, encoding="utf-8")
    with pytest.raises(ValueError, match="other columns"):
        write_ablation(tmp_path, make_cfg(tmp_path).bootstrap)
    assert table.read_text(encoding="utf-8") == old


def test_repo_ablation_table_survives_a_run_without_local_reports(tmp_path: Path) -> None:
    repo = Path(__file__).parents[1] / "eval" / "reports" / "retrieval_ablation.md"
    copy = tmp_path / "retrieval_ablation.md"
    copy.write_text(repo.read_text(encoding="utf-8"), encoding="utf-8")
    write_ablation(tmp_path, make_cfg(tmp_path).bootstrap)
    assert copy.read_text(encoding="utf-8") == repo.read_text(encoding="utf-8")
