from pathlib import Path

import pytest

from mifid_compass.chunking.structural import (
    ChunkingConfig,
    ChunkRole,
    chunk_document,
    chunk_unit,
    fixed_size_chunks,
)
from mifid_compass.ingest.html_boe import parse_boe_html
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import (
    HierarchyLevel,
    HierarchyNode,
    LegalDocument,
    LegalUnit,
    Paragraph,
    UnitKind,
)

FIXTURE = Path(__file__).parent / "fixtures" / "boe_sample.html"


def words(n: int, word: str = "palabra") -> str:
    return " ".join([word] * n)


def count_words(text: str) -> int:
    """Deterministic counter for tests: 1 token per word."""
    return len(text.split())


def make_doc(paragraphs: list[Paragraph]) -> LegalDocument:
    unit = LegalUnit(
        unit_id="art-10",
        kind=UnitKind.ARTICLE,
        number="10",
        heading="Artículo 10. Prueba.",
        title="Prueba",
        hierarchy=[HierarchyNode(level=HierarchyLevel.TITLE, label="TÍTULO I", title="Uno")],
        paragraphs=paragraphs,
    )
    return LegalDocument(
        doc_id="doc", title="Ley X", layer=Layer.NATIONAL, language="es", units=[unit]
    )


def para(ref: str | None, n: int, quoted: bool = False) -> Paragraph:
    label = f"{ref}. " if ref else ""
    return Paragraph(text=f"{label}{words(n)}", ref=ref, label=ref, quoted=quoted)


CFG = ChunkingConfig(max_tokens=50, min_tokens=20)


def test_parent_holds_whole_unit_and_children_point_to_it() -> None:
    doc = make_doc([para("1", 10), para("2", 10)])
    parent, *children = chunk_unit(doc, doc.units[0], CFG, count_words)

    assert parent.role is ChunkRole.PARENT
    assert parent.chunk_id == "doc:art-10"
    assert parent.body.count("palabra") == 20
    assert all(c.parent_id == parent.chunk_id for c in children)
    assert parent.header == "Ley X > TÍTULO I Uno > Artículo 10. Prueba."
    assert children[0].text.startswith(parent.header)


def test_small_apartados_are_packed_until_min_tokens() -> None:
    doc = make_doc([para("1", 8), para("2", 8), para("3", 8), para("4", 30)])
    children = chunk_unit(doc, doc.units[0], CFG, count_words)[1:]
    assert [c.citation for c in children] == ["Art. 10.1-3", "Art. 10.4"]


def test_apartado_is_not_split_when_it_fits() -> None:
    doc = make_doc([para("1", 15), para("1", 15), para("2", 25)])  # continuation of 1
    children = chunk_unit(doc, doc.units[0], CFG, count_words)[1:]
    assert children[0].paragraph_refs == ["1"]
    assert children[0].body.count("\n") == 1


def test_oversized_apartado_is_split_and_budget_respected() -> None:
    long_text = ". ".join(words(15) for _ in range(8)) + "."
    doc = make_doc([Paragraph(text=f"1. {long_text}", ref="1", label="1"), para("2", 5)])
    children = chunk_unit(doc, doc.units[0], CFG, count_words)[1:]
    assert len(children) > 2
    assert all(c.tokens <= CFG.max_tokens for c in children)
    assert all(c.paragraph_refs[0] == "1" for c in children[:-1])


def test_run_on_sentence_is_split_on_words() -> None:
    doc = make_doc([para("1", 130)])
    children = chunk_unit(doc, doc.units[0], CFG, count_words)[1:]
    assert all(c.tokens <= CFG.max_tokens for c in children)
    assert sum(c.tokens for c in children) == 131  # label "1." + 130 words


def test_trailing_small_piece_is_merged() -> None:
    doc = make_doc([para("1", 30), para("2", 3)])
    children = chunk_unit(doc, doc.units[0], CFG, count_words)[1:]
    assert [c.citation for c in children] == ["Art. 10.1-2"]


def test_quoted_text_can_be_excluded() -> None:
    doc = make_doc([para("1", 5), para(None, 5, quoted=True)])
    cfg = ChunkingConfig(max_tokens=50, min_tokens=20, include_quoted=False)
    parent = chunk_unit(doc, doc.units[0], cfg, count_words)[0]
    assert parent.tokens == 6


def test_chunking_real_parser_output() -> None:
    doc = parse_boe_html(FIXTURE.read_bytes(), doc_id="ley-test")
    chunks = chunk_document(doc)
    ids = [c.chunk_id for c in chunks]
    assert len(ids) == len(set(ids))
    parents = {c.chunk_id for c in chunks if c.role is ChunkRole.PARENT}
    assert parents == {f"ley-test:{u.unit_id}" for u in doc.units}
    assert {c.citation for c in chunks if c.unit_id == "da-1"} == {"DA 1"}


def test_fixed_size_baseline() -> None:
    doc = make_doc([para("1", 100), para("2", 100)])
    chunks = fixed_size_chunks(doc, size=50, overlap=10, count=count_words)
    assert all(c.tokens <= 50 for c in chunks)
    assert chunks[1].tokens == 50 and len(chunks) == 5  # 202 words, step 40
    with pytest.raises(ValueError):
        fixed_size_chunks(doc, size=10, overlap=10)
