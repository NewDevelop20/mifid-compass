"""Direct lookup of provisions cited in the query, and the shared reference extractor."""

from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from mifid_compass.chunking.structural import ChunkingConfig
from mifid_compass.index import store
from mifid_compass.index.build import build_index
from mifid_compass.index.docstore import DocStore
from mifid_compass.index.embedder import HashingEmbedder
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph, UnitKind
from mifid_compass.references import Act, ReferenceExtractor, load_acts
from mifid_compass.retrieval.citations import CitationLookup, CitationsConfig, query_language
from mifid_compass.retrieval.hybrid import SearchMode
from mifid_compass.retrieval.layered import RetrievalConfig, Strategy, retrieve

ROOT = Path(__file__).resolve().parents[1]
ACTS = {
    "dr-2017-565": Act(doc_ids=["dr-2017-565-en"],
                       aliases=["MiFID II Delegated Regulation", "Delegated Regulation"]),
    "mifid2": Act(doc_ids=["mifid2-en", "mifid2-es"], aliases=["MiFID II", "MiFID"]),
}  # fmt: skip


def test_extractor_is_shared_and_resolves_self_references() -> None:
    ex = ReferenceExtractor(ACTS)
    refs = ex.extract("Article 62(2) of the MiFID II Delegated Regulation states").resolved
    assert [(r.act, r.unit_id, r.paragraph) for r in refs] == [("dr-2017-565", "art-62", "2")]
    # inside an act: bare and "this Directive" citations belong to it
    text = "in accordance with Article 16(3) and Article 24 of this Directive"
    assert ex.extract(text).resolved == []
    inside = ex.extract(text, default_act="mifid2").resolved
    assert [(r.unit_id, r.paragraph) for r in inside] == [("art-16", "3"), ("art-24", None)]
    assert ex.extract("artículo 25 del presente Reglamento", default_act="mifid2").resolved
    # another act is still another act
    other = ex.extract("Article 5 of the UCITS Directive", default_act="mifid2")
    assert other.resolved == [] and other.unresolved


def test_repo_acts_load() -> None:
    acts = load_acts(ROOT / "configs" / "eval.yaml")
    assert (
        acts["mifid2"].doc_ids == ["mifid2-en", "mifid2-es"]
        and "MiFID II" in acts["mifid2"].aliases
    )


def test_query_language() -> None:
    assert query_language("¿Qué dice el artículo 25 de MiFID II?") == "es"
    assert query_language("What does Article 25 of MiFID II require?") == "en"


# --- lookup on an in-memory index ------------------------------------------------------------


def art(uid: str, *paras: str) -> LegalUnit:
    return LegalUnit(unit_id=uid, kind=UnitKind.ARTICLE, number=uid[4:], heading=uid,
                     paragraphs=[Paragraph(text=f"{i}. {t}", ref=str(i), label=str(i))
                                 for i, t in enumerate(paras, 1)])  # fmt: skip


FILLER = " ".join(f"word{i}" for i in range(70))
DR = LegalDocument(doc_id="dr-2017-565-en", title="DR", layer=Layer.LEVEL_2, language="en", units=[
    art("art-62", f"depreciation ten percent portfolio {FILLER}",
        f"instrument by instrument basis unless agreed {FILLER}"),
    art("art-63", "other text on statements"),
])  # fmt: skip
MIFID_EN = LegalDocument(doc_id="mifid2-en", title="M", layer=Layer.LEVEL_1, language="en",
                         units=[art("art-25", "suitability assessment english")])  # fmt: skip
MIFID_ES = LegalDocument(doc_id="mifid2-es", title="M", layer=Layer.LEVEL_1, language="es",
                         units=[art("art-25", "evaluación de la idoneidad española")])  # fmt: skip
QA = LegalDocument(doc_id="esma-qa", title="Q", layer=Layer.LEVEL_3_QA, language="en", units=[
    LegalUnit(unit_id="q-8.8", kind=UnitKind.QA, number="8.8", heading="q", title="q",
              paragraphs=[Paragraph(text="flexibility agreement with clients instrument basis")]),
])  # fmt: skip


@pytest.fixture(scope="module")
def client() -> QdrantClient:
    c = store.connect(None, ":memory:")
    build_index([DR, MIFID_EN, MIFID_ES, QA], HashingEmbedder(dim=128), c, DocStore(":memory:"),
                "c", ChunkingConfig(max_tokens=60, min_tokens=5))  # fmt: skip
    return c


def test_lookup_puts_the_cited_paragraph_first(client: QdrantClient) -> None:
    lk = CitationLookup(ACTS, max_chunks_per_unit=3)
    q = "Article 62(2) of the MiFID II Delegated Regulation: what flexibility is allowed?"
    hits = lk.lookup(client, "c", q)
    assert {h.chunk.unit_id for h in hits} == {"art-62"} and len(hits) >= 2
    assert "2" in hits[0].chunk.paragraph_refs  # the cited paragraph comes first
    assert hits[0].extra["cited"].startswith("Article 62(2)")
    assert lk.lookup(client, "c", "no citation here") == []
    assert lk.lookup(client, "c", "Article 99 of MiFID II") == []  # not in the index


def test_lookup_picks_the_language_of_the_query(client: QdrantClient) -> None:
    lk = CitationLookup(ACTS)
    es = lk.lookup(client, "c", "¿Qué exige el artículo 25 de MiFID II?")
    en = lk.lookup(client, "c", "What does Article 25 of MiFID II require?")
    assert {h.chunk.doc_id for h in es} == {"mifid2-es"}
    assert {h.chunk.doc_id for h in en} == {"mifid2-en"}


@pytest.mark.parametrize("strategy", list(Strategy))
def test_retrieve_with_citations_on_top_without_duplicates(client: QdrantClient,
                                                           strategy: Strategy) -> None:  # fmt: skip
    cfg = RetrievalConfig(strategy=strategy, citations=CitationsConfig(enabled=True))
    q = "flexibility agreement with clients, Article 62(2) of the Delegated Regulation"
    hits = retrieve(client, "c", HashingEmbedder(dim=128), q, cfg, k=10, mode=SearchMode.DENSE,
                    citations=CitationLookup(ACTS))  # fmt: skip
    units = [(h.chunk.doc_id, h.chunk.unit_id) for h in hits]
    first = units.index(("dr-2017-565-en", "art-62"))
    assert first == 0
    # the unit's chunks are only the cited ones at the top: none further down
    assert all(u != ("dr-2017-565-en", "art-62") for u in units[first + 3 :])
    assert len(hits) <= 10
    with pytest.raises(ValueError, match="needs a CitationLookup"):
        retrieve(client, "c", HashingEmbedder(dim=128), q, cfg, k=10)
    assert cfg.describe().endswith("+cited")
