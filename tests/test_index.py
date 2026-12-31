import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from qdrant_client import QdrantClient

from mifid_compass.chunking.structural import ChunkingConfig
from mifid_compass.index import store
from mifid_compass.index.build import build_index
from mifid_compass.index.docstore import DocStore
from mifid_compass.index.embedder import HashingEmbedder
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph, UnitKind
from mifid_compass.retrieval.hybrid import SearchFilters, SearchMode, search

COLLECTION = "test"


def make_doc(
    doc_id: str, layer: Layer, language: str, articles: dict[str, list[str]]
) -> LegalDocument:
    units = [
        LegalUnit(
            unit_id=f"art-{n}",
            kind=UnitKind.ARTICLE,
            number=n,
            heading=f"Article {n}",
            paragraphs=[
                Paragraph(text=f"{i + 1}. {t}", ref=str(i + 1), label=str(i + 1))
                for i, t in enumerate(texts)
            ],
        )
        for n, texts in articles.items()
    ]
    return LegalDocument(doc_id=doc_id, title=doc_id, layer=layer, language=language, units=units)


LAW = make_doc(
    "law", Layer.LEVEL_1, "en",
    {"24": ["Firms shall act honestly, fairly and professionally.",
            "Inducements paid by third parties are prohibited for independent advice."],
     "25": ["Firms shall obtain information about the client knowledge and experience.",
            "Suitability assessment covers financial situation and investment objectives."]},
)  # fmt: skip
LEY = make_doc(
    "ley",
    Layer.NATIONAL,
    "es",
    {"204": ["La empresa evaluará la idoneidad del producto para el cliente."]},
)

# Tiny budget so each paragraph becomes its own child chunk.
CFG = ChunkingConfig(max_tokens=12, min_tokens=1)


@pytest.fixture
def index() -> tuple[QdrantClient, DocStore, HashingEmbedder]:
    client = store.connect(None, ":memory:")
    docstore = DocStore(":memory:")
    embedder = HashingEmbedder()
    build_index([LAW, LEY], embedder, client, docstore, COLLECTION, CFG)
    return client, docstore, embedder


def test_build_indexes_children_and_stores_parents(index) -> None:  # type: ignore[no-untyped-def]
    client, docstore, _ = index
    assert client.count(COLLECTION).count == 5  # 2 + 2 + 1 paragraphs
    assert docstore.count() == 5 + 3  # children + 3 parent articles


def test_hybrid_search_returns_child_with_parent(index) -> None:  # type: ignore[no-untyped-def]
    client, docstore, embedder = index
    hits = search(client, COLLECTION, embedder, "inducements independent advice", k=3,
                  docstore=docstore)  # fmt: skip
    top = hits[0]
    assert top.chunk.citation == "Art. 24.2"
    assert top.parent is not None and top.parent.chunk_id == "law:art-24"
    assert "honestly" in top.parent.body  # the whole article is available for generation


@pytest.mark.parametrize("mode", list(SearchMode))
def test_all_modes_and_filters(index, mode: SearchMode) -> None:  # type: ignore[no-untyped-def]
    client, _, embedder = index
    hits = search(client, COLLECTION, embedder, "cliente idoneidad", k=5, mode=mode,
                  filters=SearchFilters(languages=["es"]))  # fmt: skip
    assert hits and {h.chunk.doc_id for h in hits} == {"ley"}
    hits = search(client, COLLECTION, embedder, "client", k=5, mode=mode,
                  filters=SearchFilters(layers=["level_1"]))  # fmt: skip
    assert {h.chunk.doc_id for h in hits} == {"law"}


def test_rebuild_is_incremental(index) -> None:  # type: ignore[no-untyped-def]
    client, docstore, embedder = index
    stats = build_index([LAW, LEY], embedder, client, docstore, COLLECTION, CFG)
    assert stats.embedded == 0 and stats.unchanged == 5

    changed = make_doc("law", Layer.LEVEL_1, "en",
                       {"24": ["Firms shall act honestly, fairly and professionally."],
                        "25": ["Firms shall obtain information about the client knowledge.",
                               "Suitability assessment covers financial situation and investment objectives."]})  # fmt: skip
    stats = build_index([changed], embedder, client, docstore, COLLECTION, CFG)
    assert (stats.embedded, stats.unchanged, stats.deleted) == (1, 2, 1)
    assert client.count(COLLECTION).count == 4
    assert docstore.get(["law:art-24#1"]) == {}


def test_dimension_mismatch_is_reported(index) -> None:  # type: ignore[no-untyped-def]
    client, docstore, _ = index
    with pytest.raises(ValueError, match="--recreate"):
        build_index([LAW], HashingEmbedder(dim=32), client, docstore, COLLECTION, CFG)


@pytest.mark.skipif(
    not os.environ.get("MIFID_TEST_BGE"), reason="set MIFID_TEST_BGE=1 (downloads ~2.3 GB)"
)
def test_bge_m3_cross_lingual() -> None:
    from mifid_compass.index.embedder import BGEM3Embedder

    e = BGEM3Embedder()
    q = e.embed_query("¿Qué información debe obtener la empresa sobre el cliente?")
    en, other = e.embed_documents([
        "The firm shall obtain the necessary information regarding the client's knowledge.",
        "This Regulation shall enter into force on the twentieth day.",
    ])  # fmt: skip

    def dot(a: list[float], b: list[float]) -> float:
        return sum(x * y for x, y in zip(a, b, strict=True))

    assert dot(q.dense, en.dense) > dot(q.dense, other.dense) + 0.1
    assert en.sparse and all(w > 0 for w in en.sparse.values())


def test_docstore_is_readable_from_another_thread(
    index: tuple[QdrantClient, DocStore, HashingEmbedder],
) -> None:
    # the API builds the store at start-up and answers from a thread pool
    _, docstore, _ = index
    with ThreadPoolExecutor(max_workers=1) as pool:
        found = pool.submit(docstore.get, ["law:art-24#1"]).result()
    assert set(found) == {"law:art-24#1"}
