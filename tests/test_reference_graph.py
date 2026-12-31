"""Cross-reference graph: building from documents, saving, and context expansion."""

from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from mifid_compass.chunking.structural import ChunkingConfig
from mifid_compass.index import store
from mifid_compass.index.build import build_index
from mifid_compass.index.docstore import DocStore
from mifid_compass.index.embedder import HashingEmbedder
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Link, Paragraph, UnitKind
from mifid_compass.references import Act
from mifid_compass.retrieval.graph import (
    ExpansionConfig,
    GraphExpander,
    InsertAt,
    build_graph,
    link_acts,
    load_graph,
    save_graph,
)
from mifid_compass.retrieval.hybrid import SearchMode
from mifid_compass.retrieval.layered import RetrievalConfig, Strategy, retrieve

ACTS = {
    "mifid2": Act(doc_ids=["mifid2-en"], aliases=["MiFID II", "Directive 2014/65/EU"]),
    "dr": Act(doc_ids=["dr-en"], aliases=["Delegated Regulation", "Regulation (EU) 2017/565"]),
    "ley": Act(doc_ids=["ley-es"], aliases=["Ley 6/2023"]),
}  # fmt: skip


def unit(uid: str, text: str, kind: UnitKind = UnitKind.ARTICLE,
         links: list[Link] | None = None) -> LegalUnit:  # fmt: skip
    return LegalUnit(unit_id=uid, kind=kind, number=uid.split("-")[-1], heading=uid, title=uid,
                     paragraphs=[Paragraph(text=text, links=links or [])])  # fmt: skip


def doc(doc_id: str, layer: Layer, lang: str, *units: LegalUnit) -> LegalDocument:
    return LegalDocument(doc_id=doc_id, title=doc_id, layer=layer, language=lang, units=list(units))


MIFID = doc("mifid2-en", Layer.LEVEL_1, "en",
            unit("art-24", "costs information; see Article 25 of this Directive and Article 24"),
            unit("art-25", "suitability assessment knowledge experience"),
            unit("art-26", "Article 50 of the Delegated Regulation and Article 99 of MiFID II"))  # fmt: skip
DR = doc("dr-en", Layer.LEVEL_2, "en",
         unit("art-50", "costs and charges disclosure aggregated ex ante ex post"),
         unit("art-62", "depreciation reporting, as required by Article 25(6) of MiFID II"))  # fmt: skip
LEY = doc("ley-es", Layer.NATIONAL, "es", unit(
    "art-206", "según lo previsto en el artículo 62 del Reglamento",
    links=[Link(text="artículo 62 del Reglamento (UE) 2017/565",
                href="https://www.boe.es/buscar/act.php?id=DOUE-L-2017-80000")]))  # fmt: skip
QA = doc("esma-qa", Layer.LEVEL_3_QA, "en",
         unit("q-9.1", "Under Article 24(4) MiFID II and Article 50 of the Delegated Regulation",
              kind=UnitKind.QA),
         unit("q-9.2", "Article 24 requires", kind=UnitKind.QA))  # fmt: skip
DOCS = [MIFID, DR, LEY, QA]


def test_build_graph_edges() -> None:
    g = build_graph(DOCS, ACTS)
    # bare and "this Directive" citations inside an act belong to it; no self-loop
    assert g["mifid2-en:art-24"] == [("mifid2", "art-25")]
    # other acts by alias; units outside the corpus (art-99) are dropped
    assert g["mifid2-en:art-26"] == [("dr", "art-50")]
    assert g["dr-en:art-62"] == [("mifid2", "art-25")]
    # Q&As: only citations with an act ("Article 24 requires" is ambiguous)
    assert g["esma-qa:q-9.1"] == [("mifid2", "art-24"), ("dr", "art-50")]
    assert "esma-qa:q-9.2" not in g
    # BOE link: the target act is recognised from "2017/565" in the link text
    assert link_acts(DOCS, ACTS) == {"DOUE-L-2017-80000": "dr"}
    assert g["ley-es:art-206"] == [("dr", "art-62")]


def test_save_and_load(tmp_path: Path) -> None:
    g = build_graph(DOCS, ACTS)
    path = tmp_path / "graph.json"
    save_graph(g, path)
    assert load_graph(path) == g


# --- expansion on an in-memory index ---------------------------------------------------------


@pytest.fixture(scope="module")
def client() -> QdrantClient:
    c = store.connect(None, ":memory:")
    build_index(DOCS, HashingEmbedder(dim=128), c, DocStore(":memory:"), "c",
                ChunkingConfig(max_tokens=60, min_tokens=5))  # fmt: skip
    return c


def expander(**cfg: object) -> GraphExpander:
    return GraphExpander(build_graph(DOCS, ACTS), ACTS, ExpansionConfig(enabled=True, **cfg))  # type: ignore[arg-type]


def keys(hits: list) -> list[str]:  # type: ignore[type-arg]
    out: list[str] = []
    for h in hits:
        k = f"{h.chunk.doc_id}:{h.chunk.unit_id}"
        if k not in out:
            out.append(k)
    return out


def test_expansion_adds_cited_units_after_the_seeds(client: QdrantClient) -> None:
    cfg = RetrievalConfig(strategy=Strategy.BASELINE)
    q = "Under Article 24(4) MiFID II costs"
    base = retrieve(client, "c", HashingEmbedder(dim=128), q, cfg, k=3, mode=SearchMode.DENSE)
    exp = expander(seeds=1, max_added=2, promote=False)
    out = exp.expand(client, "c", base)
    seed = keys(base)[0]
    targets = [f"{a}:{u}" for a, u in build_graph(DOCS, ACTS).get(seed, [])]
    added = [k for k in keys(out) if k not in keys(base)]
    assert keys(out)[0] == seed
    assert len(added) <= 2
    for k in added:  # every new unit is cited by the seed, and sits right after it
        assert any(k.endswith(t.split(":", 1)[1]) for t in targets)
    assert keys(out)[1 : 1 + len(added)] == added


def test_promotion_moves_a_cited_unit_up(client: QdrantClient) -> None:
    from mifid_compass.retrieval.citations import fetch_unit_chunks
    from mifid_compass.retrieval.hybrid import Hit

    def hits_of(*pairs: tuple[str, str]) -> list[Hit]:
        out = []
        for d, u in pairs:
            out += [Hit(chunk=c, score=1.0) for c in fetch_unit_chunks(client, "c", [d], u)]
        return out

    ranked = hits_of(("esma-qa", "q-9.1"), ("mifid2-en", "art-25"), ("dr-en", "art-50"))
    promoted = expander(seeds=1, max_added=5).expand(client, "c", ranked)
    assert keys(promoted) == ["esma-qa:q-9.1", "mifid2-en:art-24", "dr-en:art-50",
                              "mifid2-en:art-25"]  # fmt: skip
    kept = expander(seeds=1, max_added=5, promote=False).expand(client, "c", ranked)
    assert keys(kept) == ["esma-qa:q-9.1", "mifid2-en:art-24", "mifid2-en:art-25",
                          "dr-en:art-50"]  # fmt: skip
    at_end = expander(seeds=1, max_added=5, insert=InsertAt.END).expand(client, "c", ranked)
    assert keys(at_end) == ["esma-qa:q-9.1", "mifid2-en:art-25", "mifid2-en:art-24",
                            "dr-en:art-50"]  # fmt: skip
    assert len(expander(seeds=1, max_added=1).expand(client, "c", ranked)) == len(ranked) + 1
    # target_layers: only cited units of those layers are added or promoted
    eu_l2 = expander(seeds=1, max_added=5, target_layers=[Layer.LEVEL_2]).expand(
        client, "c", ranked
    )
    assert keys(eu_l2) == ["esma-qa:q-9.1", "dr-en:art-50", "mifid2-en:art-25"]


def test_retrieve_requires_an_expander_when_enabled(client: QdrantClient) -> None:
    cfg = RetrievalConfig(strategy=Strategy.BASELINE)
    cfg.expansion = ExpansionConfig(enabled=True, seeds=2, max_added=3)
    with pytest.raises(ValueError, match="needs a GraphExpander"):
        retrieve(client, "c", HashingEmbedder(dim=128), "costs", cfg, k=5)
    assert cfg.describe() == "baseline+graph2x3"
