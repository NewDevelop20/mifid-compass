"""LLM layer (fake + Ollama over a mocked HTTP) and the bilingual query."""

from pathlib import Path

import httpx
import pytest
from qdrant_client import QdrantClient

from mifid_compass.chunking.structural import ChunkingConfig
from mifid_compass.config import Settings
from mifid_compass.index import store
from mifid_compass.index.build import build_index
from mifid_compass.index.docstore import DocStore
from mifid_compass.index.embedder import HashingEmbedder
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph, UnitKind
from mifid_compass.llm import FakeLLM, OllamaLLM, get_llm
from mifid_compass.references import Act
from mifid_compass.retrieval.bilingual import (
    BilingualConfig,
    QueryTranslator,
    fuse_bilingual,
    prompt_for,
)
from mifid_compass.retrieval.citations import CitationLookup
from mifid_compass.retrieval.hybrid import SearchMode
from mifid_compass.retrieval.layered import RetrievalConfig, Strategy, retrieve

# --- LLM layer -------------------------------------------------------------------------------


def test_fake_llm_answers_and_records() -> None:
    llm = FakeLLM({"idoneidad": "suitability"})
    assert llm.complete("traduce: idoneidad") == "suitability"
    assert llm.complete("nothing") == "" and llm.prompts == ["traduce: idoneidad", "nothing"]
    assert FakeLLM(lambda p: p.upper()).complete("ab") == "AB"


def test_ollama_llm_posts_a_deterministic_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}  # type: ignore[type-arg]

    def fake_post(url: str, json: dict, timeout: float) -> httpx.Response:  # type: ignore[type-arg]
        seen.update(url=url, body=json)
        return httpx.Response(200, json={"message": {"content": "  Hello  "}},
                              request=httpx.Request("POST", url))  # fmt: skip

    monkeypatch.setattr(httpx, "post", fake_post)
    llm = OllamaLLM("m", "http://host:1/")
    assert llm.complete("hola", system="sys") == "Hello"
    assert seen["url"] == "http://host:1/api/chat"
    assert seen["body"]["messages"] == [{"role": "system", "content": "sys"},
                                        {"role": "user", "content": "hola"}]  # fmt: skip
    assert seen["body"]["options"]["temperature"] == 0.0 and seen["body"]["stream"] is False
    assert llm.name == "ollama:m"


def test_get_llm_by_provider() -> None:
    assert isinstance(get_llm(Settings(llm_provider="ollama")), OllamaLLM)


def test_get_llm_passes_timeout_and_max_tokens_to_ollama() -> None:
    llm = get_llm(Settings(llm_provider="ollama", llm_timeout_s=7.0, llm_max_tokens=99))
    assert isinstance(llm, OllamaLLM)
    assert llm.timeout_s == 7.0 and llm.options["num_predict"] == 99


# --- translation -----------------------------------------------------------------------------


def test_translator_detects_direction_and_caches(tmp_path: Path) -> None:
    llm = FakeLLM({"from Spanish to English": "“What is suitability?”",
                   "from English to Spanish": "¿Qué es la idoneidad?"})  # fmt: skip
    cache = tmp_path / "t.json"
    t = QueryTranslator(llm, cache)
    assert t.translate("¿Qué es la idoneidad?") == ("What is suitability?", "en")
    assert t.translate("What is suitability?") == ("¿Qué es la idoneidad?", "es")
    assert t.translate("¿Qué es la idoneidad?")[0] == "What is suitability?"
    assert len(llm.prompts) == 2  # the repeated question came from the cache
    again = QueryTranslator(FakeLLM(), cache)  # a new process reads the cache file
    assert again.translate("¿Qué es la idoneidad?")[0] == "What is suitability?"
    assert QueryTranslator(FakeLLM()).translate("hola")[0] == "hola"  # empty answer: as is
    assert "from Spanish to English" in prompt_for("x", "es", "en")


# --- fusion and retrieval --------------------------------------------------------------------


def art(uid: str, text: str) -> LegalUnit:
    return LegalUnit(unit_id=uid, kind=UnitKind.ARTICLE, number=uid[4:], heading=uid,
                     paragraphs=[Paragraph(text=text)])  # fmt: skip


EN = LegalDocument(doc_id="mifid2-en", title="M", layer=Layer.LEVEL_1, language="en", units=[
    art("art-25", "suitability assessment knowledge experience investment objectives"),
    art("art-27", "best execution venues price costs speed"),
])  # fmt: skip
ES = LegalDocument(doc_id="mifid2-es", title="M", layer=Layer.LEVEL_1, language="es", units=[
    art("art-25", "evaluación de la idoneidad conocimientos experiencia objetivos"),
    art("art-27", "mejor ejecución centros precio costes rapidez"),
])  # fmt: skip
ACTS = {"mifid2": Act(doc_ids=["mifid2-en", "mifid2-es"], aliases=["MiFID II"])}


@pytest.fixture(scope="module")
def client() -> QdrantClient:
    c = store.connect(None, ":memory:")
    build_index([EN, ES], HashingEmbedder(dim=256), c, DocStore(":memory:"), "c",
                ChunkingConfig(max_tokens=60, min_tokens=5))  # fmt: skip
    return c


def test_fusion_merges_language_versions_of_a_unit(client: QdrantClient) -> None:
    from mifid_compass.retrieval.citations import fetch_unit_chunks
    from mifid_compass.retrieval.hybrid import Hit

    def hits(doc: str, *units: str) -> list[Hit]:
        return [
            Hit(chunk=c, score=1.0) for u in units for c in fetch_unit_chunks(client, "c", [doc], u)
        ]

    es = hits("mifid2-es", "art-27", "art-25")
    en = hits("mifid2-en", "art-25", "art-27")
    act_of = {"mifid2-en": "mifid2", "mifid2-es": "mifid2"}
    fused = fuse_bilingual({"original": es, "translated": en}, act_of,
                           {"original": 1.0, "translated": 1.0}, 60)  # fmt: skip
    assert [h.chunk.unit_id for h in fused] == ["art-27", "art-25"]  # tie: first-ranked wins
    assert len(fused) == 2  # one entry per (act, unit), not per language
    heavier = fuse_bilingual({"original": es, "translated": en}, act_of,
                             {"original": 1.0, "translated": 2.0}, 60)  # fmt: skip
    assert heavier[0].chunk.unit_id == "art-25" and heavier[0].chunk.doc_id == "mifid2-en"


@pytest.mark.parametrize("strategy", [Strategy.BASELINE, Strategy.LAYER_RRF])
def test_retrieve_bilingual_finds_the_english_version(client: QdrantClient,
                                                      strategy: Strategy) -> None:  # fmt: skip
    q = "¿Qué exige la evaluación de la idoneidad?"
    llm = FakeLLM({"from Spanish to English": "suitability assessment knowledge experience"})
    cfg = RetrievalConfig(strategy=strategy, bilingual=BilingualConfig(enabled=True))
    hits = retrieve(client, "c", HashingEmbedder(dim=256), q, cfg, k=10, mode=SearchMode.DENSE,
                    citations=CitationLookup(ACTS), translator=QueryTranslator(llm))  # fmt: skip
    docs = {(h.chunk.doc_id, h.chunk.unit_id) for h in hits}
    assert ("mifid2-en", "art-25") in docs or ("mifid2-es", "art-25") in docs
    assert hits[0].chunk.unit_id == "art-25"
    assert len(llm.prompts) == 1
    with pytest.raises(ValueError, match="needs a QueryTranslator"):
        retrieve(client, "c", HashingEmbedder(dim=256), q, cfg, k=10)
    assert cfg.describe().startswith(f"{strategy.value}+bilingual")
