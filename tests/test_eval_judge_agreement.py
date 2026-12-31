"""Judge-human agreement: blind sample export and scoring."""

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from mifid_compass.eval.judge_agreement import agreement, export, sample_claims, score

REPORT = {
    "label": "x",
    "items": [
        {"id": "a", "question": "¿Q?", "answer": "A [S1].", "citations": ["S1 MiFID II, Art. 25"],
         "judge": {"claims": [{"claim": "c1", "supported_by": ["S1"]},
                              {"claim": "gap", "gap": True, "supported_by": []},
                              {"claim": "c2", "supported_by": []}]}},
        {"id": "b", "question": "¿Q2?", "answer": "No.", "abstained": True},
    ],
}  # fmt: skip


def test_sample_skips_gaps_and_is_seeded() -> None:
    rows = sample_claims(REPORT, 10)
    assert sorted(r["claim"] for r in rows) == ["c1", "c2"]
    assert sample_claims(REPORT, 1, seed=3) == sample_claims(REPORT, 1, seed=3)


def test_export_is_blind_and_score_reads_labels(tmp_path: Path) -> None:
    report = tmp_path / "r.json"
    report.write_text(json.dumps(REPORT), encoding="utf-8")
    csv_path, sidecar = export(report, tmp_path, 10, 0)
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert "judge_supported" not in rows[0] and all(r["human_supported"] == "" for r in rows)
    verdicts = json.loads(sidecar.read_text(encoding="utf-8"))
    for r in rows:  # the human agrees on c1 and says c2 is supported too
        r["human_supported"] = "sí"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    result = score(csv_path)
    assert result["n"] == 2 and result["agreement"] == 0.5 and result["judge_strict"] == 1
    assert sorted(verdicts.values()) == [False, True]


def test_agreement_and_kappa() -> None:
    perfect = agreement([(True, True), (False, False)])
    assert perfect["agreement"] == 1.0 and perfect["kappa"] == 1.0
    lenient = agreement([(True, True), (False, True), (True, True), (False, False)])
    assert lenient["judge_lenient"] == 1 and lenient["agreement"] == 0.75
    assert lenient["kappa"] == pytest.approx(0.5)
    with pytest.raises(ValueError):
        agreement([])


def _source_report() -> tuple[dict[str, Any], list[Any]]:
    from mifid_compass.generation.config import GenerationConfig
    from tests.test_generation import HITS, TITLES

    report = {
        "label": "y",
        "config": {"judge": "j:model", "faithfulness_context": "cited",
                   "generation": GenerationConfig().model_dump(mode="json")},
        "items": [{"id": "a", "question": "¿Q?", "answer": "A [S2].",
                   "citations": ["S2 Delegated Regulation 2017/565, Art. 54.2"],
                   "judge": {"claims": [{"claim": "c1", "supported_by": ["S2"]}]}}],
    }  # fmt: skip
    return report, [HITS, TITLES]


def test_source_texts_only_when_the_judge_prompt_is_cached() -> None:
    from mifid_compass.eval.judge import SYSTEM, support_prompt
    from mifid_compass.eval.judge_agreement import NOT_RECOVERED, judge_sources_texts
    from mifid_compass.generation.config import GenerationConfig
    from mifid_compass.generation.context import build_sources
    from mifid_compass.llm.cache import cache_key

    report, (hits, titles) = _source_report()
    shown = [s for s in build_sources(hits, GenerationConfig().context, titles) if s.id == "S2"]
    key = cache_key("j:model", support_prompt("¿Q?", "A [S2].", shown), SYSTEM, True)
    texts = judge_sources_texts(report, ["a"], lambda q, k: hits, titles, {key})
    assert texts["a"].startswith("[S2] Delegated Regulation 2017/565 · Art. 54.2\n")
    assert "knowledge and experience" in texts["a"] and "[S1]" not in texts["a"]
    # another index (different hits) -> a different prompt -> not substituted
    other = judge_sources_texts(report, ["a"], lambda q, k: hits[2:], titles, {key})
    assert other["a"] == NOT_RECOVERED


def test_export_with_sources_keeps_the_plain_sample(tmp_path: Path) -> None:
    report, _ = _source_report()
    path = tmp_path / "r.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    plain, _ = export(path, tmp_path, 5, 0)
    with_src, _ = export(path, tmp_path, 5, 0, lambda rep, ids: {i: "TEXT" for i in ids})
    assert plain.name == "judge_sample_y.csv" and with_src.name == "judge_sample_y_sources.csv"
    with with_src.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0])[5] == "cited_sources_text" and rows[0]["cited_sources_text"] == "TEXT"
    assert "judge_supported" not in rows[0] and rows[0]["human_supported"] == ""


def test_corpus_rebuild_matches_the_cached_judge_prompt() -> None:
    from mifid_compass.eval.judge import SYSTEM, support_prompt
    from mifid_compass.eval.judge_agreement import NOT_RECOVERED, corpus_sources_texts
    from mifid_compass.generation.config import GenerationConfig
    from mifid_compass.generation.context import build_sources
    from mifid_compass.llm.cache import cache_key

    report, (hits, titles) = _source_report()
    sources = build_sources(hits, GenerationConfig().context, titles)
    item = report["items"][0]
    item["citations"] = [f"S1 {sources[0].title}, {sources[0].citation}", "S2 x"]
    item["sources"] = [f"{s.id} {s.title} · {s.citation} ({s.layer}, {s.language})"
                       for s in sources]  # fmt: skip
    shown = sources[:2]
    key = cache_key("j:model", support_prompt("¿Q?", "A [S2].", shown), SYSTEM, True)
    chunks = [h.chunk for h in hits] + [h.parent for h in hits if h.parent is not None]
    texts = corpus_sources_texts(report, ["a"], chunks[::-1], titles, {key})  # any order
    assert texts["a"].startswith("[S1] Directive 2014/65/EU (MiFID II) · Art. 25.2; Art. 25.6\n")
    assert "provide a report" in texts["a"] and "knowledge and experience" in texts["a"]
    assert corpus_sources_texts(report, ["a"], chunks[2:], titles, {key})["a"] == NOT_RECOVERED
