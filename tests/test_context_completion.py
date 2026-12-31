"""Paragraph completion of the LLM context: retrieval.siblings, generation.context, eval.context."""

from pathlib import Path

from mifid_compass.chunking.structural import Chunk, ChunkRole
from mifid_compass.eval.compare import verdict
from mifid_compass.eval.config import load_eval_config
from mifid_compass.eval.context import (
    SavedHit,
    SavedSearch,
    evaluate,
    load_searches,
    paragraph_metrics,
    save_searches,
)
from mifid_compass.eval.schema import RelevantUnit
from mifid_compass.eval.stats import paired_comparison
from mifid_compass.generation.config import ContextConfig, GenerationConfig
from mifid_compass.generation.context import build_sources
from mifid_compass.index.docstore import DocStore
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import UnitKind
from mifid_compass.retrieval.hybrid import Hit
from mifid_compass.retrieval.siblings import attach_siblings

ROOT = Path(__file__).resolve().parents[1]


def _child(n: int, body: str, refs: list[str], unit: str = "art-25") -> Chunk:
    parent = f"mifid2-es:{unit}"
    return Chunk(chunk_id=f"{parent}#{n}", role=ChunkRole.CHILD, parent_id=parent,
                 doc_id="mifid2-es", unit_id=unit, unit_kind=UnitKind.ARTICLE,
                 layer=Layer.LEVEL_1, language="es",
                 citation=f"Art. {unit[4:]}.{'-'.join(refs)}", paragraph_refs=refs,
                 header=unit, body=body, tokens=len(body) // 4)  # fmt: skip


# Article 25: paragraph 4 is split in three, and its last piece also holds paragraph 5
P3 = _child(0, "3. conveniencia", ["3"])
P4A = _child(1, "4. a) instrumentos no complejos", ["4"])
P4B = _child(2, "mercados equivalentes", ["4"])
P4C = _child(3, "b) a iniciativa del cliente\n5. registro", ["4", "5"])
P6 = _child(4, "6. informes", ["6"])
UNIT = [P3, P4A, P4B, P4C, P6]
ON = ContextConfig(complete_paragraphs=True)


def _store(chunks: list[Chunk]) -> DocStore:
    store = DocStore(":memory:")
    store.replace_documents(["mifid2-es"], chunks)
    return store


def _hits(*chunks: Chunk) -> list[Hit]:
    hits = [Hit(chunk=c, score=1.0) for c in chunks]
    attach_siblings(hits, _store(UNIT))
    return hits


def test_children_are_in_document_order_and_of_that_unit_only() -> None:
    many = [_child(n, str(n), ["1"]) for n in range(12)]
    store = _store([*reversed(many), _child(0, "other", ["1"], unit="art-250")])
    assert [c.body for c in store.children("mifid2-es:art-25")] == [str(n) for n in range(12)]
    assert store.children("mifid2-es:art-2") == []


def test_siblings_share_a_paragraph_with_the_hit() -> None:
    cut, whole = _hits(P4C, P3)
    assert [c.chunk_id for c in cut.siblings] == [P4A.chunk_id, P4B.chunk_id]
    assert whole.siblings == []


def test_units_without_numbered_paragraphs_have_no_siblings() -> None:
    parts = [_child(0, "a", [], unit="q-1"), _child(1, "b", [], unit="q-1")]
    hit = Hit(chunk=parts[0], score=1.0)
    attach_siblings([hit], _store(parts))
    assert hit.siblings == []


def test_completion_is_off_by_default() -> None:
    (src,) = build_sources(_hits(P4C), ContextConfig())
    assert src.text == P4C.body and src.chunk_ids == [P4C.chunk_id]


def test_completes_the_paragraph_in_document_order() -> None:
    (src,) = build_sources(_hits(P4C, P6, P3), ON)
    # everything from paragraph 3 to 6 is now consecutive: no gap marks
    assert src.text == "\n".join(c.body for c in UNIT)
    assert src.citation == "Art. 25.3; Art. 25.4; Art. 25.4-5; Art. 25.6"
    (src,) = build_sources(_hits(P6, P4B), ON)
    assert src.chunk_ids == [c.chunk_id for c in (P4A, P4B, P4C, P6)]


def test_a_real_gap_stays_marked() -> None:
    far = _child(6, "9. directrices", ["9"])
    hits = [*_hits(P4C), Hit(chunk=far, score=1.0)]
    (src,) = build_sources(hits, ON)
    assert src.text.endswith("5. registro\n[...]\n9. directrices")


def test_a_source_with_nothing_missing_is_untouched() -> None:
    hits = _hits(P6, P3)
    assert build_sources(hits, ON) == build_sources(hits, ContextConfig())
    assert build_sources(hits, ON)[0].text == "6. informes\n[...]\n3. conveniencia"


def test_completion_only_spends_what_the_sources_left() -> None:
    other = Hit(chunk=_child(0, "x" * 400, ["1"], unit="art-30"), score=0.5)
    hits = [*_hits(P4C), other]
    base = build_sources(hits, ContextConfig(max_tokens=112))
    tight = build_sources(hits, ContextConfig(max_tokens=112, complete_paragraphs=True))
    assert [s.unit_id for s in base] == ["art-25", "art-30"] and tight == base
    roomy = build_sources(hits, ContextConfig(max_tokens=200, complete_paragraphs=True))
    assert [s.unit_id for s in roomy] == ["art-25", "art-30"]
    assert "no complejos" in roomy[0].text


def test_a_paragraph_over_the_maximum_stays_cut() -> None:
    (src,) = build_sources(
        _hits(P4C), ContextConfig(complete_paragraphs=True, max_paragraph_tokens=5)
    )
    assert src.text == P4C.body


def test_paragraph_metrics_tell_a_cut_paragraph_from_a_whole_one(tmp_path: Path) -> None:
    hits = [SavedHit(chunk=h.chunk, score=h.score, siblings=h.siblings) for h in _hits(P4C)]
    search = SavedSearch(id="q", question="¿?", hits=hits, relevant=[
        RelevantUnit(act="mifid2", unit_id="art-25", paragraph="4.a"),
        RelevantUnit(act="mifid2", unit_id="art-24", paragraph="1"),
        RelevantUnit(act="mifid2", unit_id="art-30"),
    ])  # fmt: skip
    search.hits[0].score = float("inf")  # a provision cited in the question
    path = tmp_path / "hits.jsonl"
    save_searches([search], path)
    assert load_searches(path) == [search]

    cfg = load_eval_config(ROOT / "configs" / "eval.yaml")
    off = paragraph_metrics(search, build_sources(search.to_hits(), ContextConfig()), cfg)
    assert (off["paragraph_recall"], off["full_paragraph_recall"]) == (0.5, 0.0)
    assert off["cut_paragraphs"] == 1.0
    asked = search.model_copy(update={"id": "ask-1", "relevant": []})
    report = evaluate([search, asked], GenerationConfig(context=ON), cfg, "t")
    assert report["items"][0]["metrics"]["full_paragraph_recall"] == 0.5
    assert report["aggregate"]["n"] == 1.0 and report["aggregate"]["cut_paragraphs"] == 0.0


def test_a_longer_context_is_not_a_loss_and_fewer_cuts_are_a_gain() -> None:
    cuts = paired_comparison([2.0] * 20, [1.0] * 20, "cut_paragraphs", 200, 1, 0.95)
    tokens = paired_comparison([10.0] * 20, [20.0] * 20, "tokens", 200, 1, 0.95)
    assert verdict([cuts, tokens]).startswith("ACCEPT: significant gain in cut_paragraphs")
    assert verdict([tokens]).startswith("NO DIFFERENCE")
