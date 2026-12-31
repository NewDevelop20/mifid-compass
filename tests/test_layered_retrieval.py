"""Layered retrieval (quota, per-layer RRF) and cross-encoder reranking with a fake model."""

from collections.abc import Sequence
from pathlib import Path

import pytest
from pydantic import ValidationError
from qdrant_client import QdrantClient

from mifid_compass.chunking.structural import Chunk, ChunkingConfig, ChunkRole
from mifid_compass.eval.config import EvalConfig
from mifid_compass.eval.retrieval import evaluate, latency_summary, layer_mix
from mifid_compass.eval.schema import GoldenItem, GoldenSet, Holdout, RelevantUnit
from mifid_compass.index import store
from mifid_compass.index.build import build_index
from mifid_compass.index.docstore import DocStore
from mifid_compass.index.embedder import HashingEmbedder
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph, UnitKind
from mifid_compass.retrieval.hybrid import Hit, SearchMode
from mifid_compass.retrieval.layered import (
    RerankPosition,
    RetrievalConfig,
    Strategy,
    group_units,
    load_retrieval_config,
    quota_order,
    retrieve,
    rrf_fuse,
)
from mifid_compass.retrieval.rerank import passage, rerank

ROOT = Path(__file__).resolve().parents[1]


class FakeReranker:
    """Scores a passage by how many of the `boost` words it contains; records its calls."""

    name = "fake-reranker"

    def __init__(self, boost: Sequence[str] = ()) -> None:
        self.boost = [w.lower() for w in boost]
        self.calls: list[int] = []

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        self.calls.append(len(passages))
        return [float(sum(w in p.lower() for w in self.boost)) for p in passages]


def hit(doc: str, unit: str, layer: Layer, score: float, n: int = 0) -> Hit:
    chunk = Chunk(chunk_id=f"{doc}:{unit}#{n}", role=ChunkRole.CHILD, parent_id=f"{doc}:{unit}",
                  doc_id=doc, unit_id=unit, unit_kind=UnitKind.ARTICLE, layer=layer,
                  language="en", citation=unit, header=f"{doc} {unit}", body=f"body of {unit}",
                  tokens=5)  # fmt: skip
    return Hit(chunk=chunk, score=score)


N, S = Layer.LEVEL_1, Layer.LEVEL_3_QA


# --- configuration ---------------------------------------------------------------------------


def test_repo_config_loads_and_validates() -> None:
    cfg = load_retrieval_config(ROOT / "configs" / "retrieval.yaml")
    assert cfg.strategy is Strategy.LAYER_RRF and not cfg.rerank.enabled
    assert cfg.citations.enabled
    assert cfg.quota.min == {"norms": 6, "supervision": 4}
    assert cfg.group_of("national") == "norms" and cfg.group_of("level_3_qa") == "supervision"
    assert load_retrieval_config(None) == RetrievalConfig()


@pytest.mark.parametrize(
    "bad",
    [
        {"groups": {"a": ["level_1"], "b": ["level_1", "level_2", "national",
                                            "level_3_guidelines", "level_3_qa"]}},
        {"groups": {"norms": ["level_1"]}},  # layers without a group
        {"quota": {"k": 5, "min": {"norms": 3, "supervision": 3}}},
        {"quota": {"min": {"other": 1}}},
        {"layer_rrf": {"weights": {"other": 1.0}}},
    ],
)  # fmt: skip
def test_invalid_configs(bad: dict) -> None:  # type: ignore[type-arg]
    with pytest.raises(ValidationError):
        RetrievalConfig.model_validate(bad)


def test_describe() -> None:
    cfg = RetrievalConfig()
    assert cfg.describe() == "baseline"
    on = cfg.rerank.model_copy(update={"enabled": True, "top_n": 20})
    assert cfg.model_copy(update={"rerank": on}).describe() == "baseline+rerank20"
    per = on.model_copy(update={"position": RerankPosition.PER_LAYER})
    rrf = cfg.model_copy(update={"strategy": Strategy.LAYER_RRF, "rerank": per})
    assert rrf.describe() == "layer_rrf+rerank20-layer"


# --- unit-level ordering ---------------------------------------------------------------------


def test_quota_keeps_score_order_but_reserves_slots() -> None:
    hits = [hit("qa", f"q-{i}", S, 1 - i / 100) for i in range(8)]  # Q&As score best
    hits += [hit("act", f"art-{i}", N, 0.5 - i / 100) for i in range(5)]
    hits.insert(1, hit("qa", "q-0", S, 0.99, n=1))  # a second chunk of the same unit
    units = group_units(hits)
    assert len(units[0]) == 2  # chunks of one unit stay together and count once
    group_of = {(h.chunk.doc_id, h.chunk.unit_id): "norms" if h.chunk.layer is N else
                "supervision" for h in hits}  # fmt: skip
    ordered = quota_order(units, group_of, {"norms": 3, "supervision": 2}, k=5)
    top = [u[0].chunk.unit_id for u in ordered[:5]]
    # the 2 best Q&As keep their place, then the 3 best articles fill the reserved slots
    assert top == ["q-0", "q-1", "art-0", "art-1", "art-2"]
    assert len(ordered) == len(units)  # nothing is dropped, the rest follows in order
    # no constraint binds: plain score order
    assert [u[0].chunk.unit_id for u in quota_order(units, group_of, {}, 5)][:2] == ["q-0", "q-1"]


def test_rrf_fuse_interleaves_groups_by_rank() -> None:
    norms = group_units([hit("act", f"art-{i}", N, 0.1) for i in range(3)])
    sup = group_units([hit("qa", f"q-{i}", S, 0.9) for i in range(3)])
    fused = rrf_fuse({"norms": norms, "supervision": sup}, {"norms": 1.0, "supervision": 1.0}, 60)
    ids = [u[0].chunk.unit_id for u in fused]
    assert set(ids[:2]) == {"art-0", "q-0"} and set(ids[2:4]) == {"art-1", "q-1"}
    weighted = rrf_fuse({"norms": norms, "supervision": sup},
                        {"norms": 1.0, "supervision": 0.5}, 60)  # fmt: skip
    assert [u[0].chunk.unit_id for u in weighted][:2] == ["art-0", "art-1"]
    assert fused[0][0].score == pytest.approx(1 / 61)


# --- reranking -------------------------------------------------------------------------------


def test_rerank_rescores_the_head_and_keeps_the_tail() -> None:
    hits = [hit("act", f"art-{i}", N, 1 - i / 10) for i in range(5)]
    fake = FakeReranker(boost=["art-2"])
    out = rerank("q", hits, fake, top_n=3)
    assert [h.chunk.unit_id for h in out] == ["art-2", "art-0", "art-1", "art-3", "art-4"]
    assert fake.calls == [3]
    assert out[0].extra["first_stage_score"] == pytest.approx(0.8)
    assert out[0].score == out[0].extra["rerank_score"] == 1.0
    assert passage(hits[0]) == "act art-0\n\nbody of art-0"  # header + body
    assert rerank("q", [], fake, 3) == []


# --- end to end on an in-memory index --------------------------------------------------------


def art(uid: str, text: str) -> LegalUnit:
    return LegalUnit(unit_id=uid, kind=UnitKind.ARTICLE, number=uid[4:], heading=uid,
                     paragraphs=[Paragraph(text=text)])  # fmt: skip


def qa(uid: str, text: str) -> LegalUnit:
    return LegalUnit(unit_id=uid, kind=UnitKind.QA, number=uid[2:], heading=uid, title=uid,
                     paragraphs=[Paragraph(text=text)])  # fmt: skip


WORDS = "suitability assessment client knowledge experience financial situation objectives"
ACT = LegalDocument(doc_id="mifid2-en", title="MiFID II", layer=Layer.LEVEL_1, language="en",
                    units=[art(f"art-{i}", f"{WORDS} provision {i}" if i < 3 else
                               f"unrelated topic number {i} venues") for i in range(1, 8)])  # fmt: skip
QAS = LegalDocument(doc_id="esma-qa", title="ESMA", layer=Layer.LEVEL_3_QA, language="en",
                    units=[qa(f"q-1.{i}", f"{WORDS} {WORDS} question {i}") for i in range(1, 9)])  # fmt: skip


@pytest.fixture(scope="module")
def client() -> QdrantClient:
    c = store.connect(None, ":memory:")
    build_index([ACT, QAS], HashingEmbedder(dim=256), c, DocStore(":memory:"), "c",
                ChunkingConfig(max_tokens=60, min_tokens=5))  # fmt: skip
    return c


def strategy(name: Strategy, **rerank: object) -> RetrievalConfig:
    cfg = RetrievalConfig(strategy=name)
    cfg.quota.min = {"norms": 3, "supervision": 2}
    cfg.quota.k = 5
    if rerank:
        cfg.rerank = cfg.rerank.model_copy(update={"enabled": True, **rerank})
    return cfg


def units_of(hits: Sequence[Hit], n: int) -> list[tuple[str, str]]:
    return [(u[0].chunk.doc_id, u[0].chunk.unit_id) for u in group_units(hits)][:n]


def test_strategies_put_norms_back_in_the_top(client: QdrantClient) -> None:
    emb = HashingEmbedder(dim=256)
    q = WORDS
    base = retrieve(client, "c", emb, q, strategy(Strategy.BASELINE), k=20, mode=SearchMode.DENSE)
    # Q&As repeat the words twice: they take the top 5 in the plain ranking
    assert all(d == "esma-qa" for d, _ in units_of(base, 5))
    quota = retrieve(client, "c", emb, q, strategy(Strategy.QUOTA), k=20, mode=SearchMode.DENSE)
    assert sum(d == "mifid2-en" for d, _ in units_of(quota, 5)) == 3
    rrf = retrieve(client, "c", emb, q, strategy(Strategy.LAYER_RRF), k=20, mode=SearchMode.DENSE)
    top2 = {d for d, _ in units_of(rrf, 2)}
    assert top2 == {"mifid2-en", "esma-qa"}
    assert len(rrf) <= 20 and len(quota) <= 20


@pytest.mark.parametrize("name", list(Strategy))
@pytest.mark.parametrize("position", list(RerankPosition))
def test_rerank_with_every_strategy(client: QdrantClient, name: Strategy,
                                    position: RerankPosition) -> None:  # fmt: skip
    emb = HashingEmbedder(dim=256)
    fake = FakeReranker(boost=["provision 2"])
    # the baseline only shows Q&As in its first chunks: the reranker needs a deeper N to see
    # the article (it can only reorder what the first stage retrieved)
    top_n = 20 if name is Strategy.BASELINE else 6
    cfg = strategy(name, top_n=top_n, position=position)
    hits = retrieve(client, "c", emb, WORDS, cfg, k=20, mode=SearchMode.DENSE, reranker=fake)
    assert units_of(hits, 1) == [("mifid2-en", "art-2")]  # the boosted unit comes first
    assert fake.calls and all(n <= top_n for n in fake.calls)
    if name is Strategy.LAYER_RRF and position is RerankPosition.PER_LAYER:
        assert len(fake.calls) == 2  # one rerank per group
    if name is Strategy.QUOTA:
        assert sum(d == "mifid2-en" for d, _ in units_of(hits, 5)) >= 3  # quota still holds
    with pytest.raises(ValueError, match="needs a reranker"):
        retrieve(client, "c", emb, WORDS, cfg, k=5)


def test_evaluator_records_strategy_latency_and_layer_mix(client: QdrantClient,
                                                          tmp_path: Path) -> None:  # fmt: skip
    cfg = EvalConfig.model_validate({
        "seed": "s", "holdout_fraction": 0.25, "min_per_section": 1, "holdout_sources": ["x"],
        "holdout_path": str(tmp_path / "h"), "golden_path": str(tmp_path / "g"),
        "out_of_scope_path": str(tmp_path / "o"), "reports_dir": str(tmp_path / "r"),
        "k_values": [1, 5, 10], "retrieve_depth": 20,
        "acts": {"mifid2": {"doc_ids": ["mifid2-en"]}},
    })  # fmt: skip
    golden = GoldenSet(seed="s", items=[GoldenItem(
        id="x:q-9.1", question=WORDS, question_lang="en", reference_answer="a",
        source_doc="x", source_unit="q-9.1", section="9", reviewed=True,
        relevant=[RelevantUnit(act="mifid2", unit_id="art-2")])])  # fmt: skip
    rcfg = strategy(Strategy.LAYER_RRF, top_n=6)
    report = evaluate(client, "c", HashingEmbedder(dim=256), golden,
                      Holdout(seed="s", fraction=0.25, units={}), cfg, mode=SearchMode.DENSE,
                      retrieval=rcfg, reranker=FakeReranker(["provision 2"]))  # fmt: skip
    assert report["config"]["strategy"] == "layer_rrf+rerank6-fused"
    assert report["config"]["reranker"] == "fake-reranker"
    assert report["config"]["retrieval"]["strategy"] == "layer_rrf"
    assert {"p50", "p95", "mean"} <= set(report["latency_ms"])
    assert report["items"][0]["first_hit_rank"] == 1
    mix = report["layer_mix@10"]
    assert mix["norms"] + mix["supervision"] == 10 and mix["has_supervision"] == 1.0


def test_layer_mix_and_latency_summary() -> None:
    cfg = RetrievalConfig()
    hits = [hit("act", "art-1", N, 1), hit("act", "art-1", N, 1, n=1), hit("qa", "q-1", S, 1)]
    mix = layer_mix(hits, cfg, 10)
    assert {k: mix[k] for k in ("norms", "supervision", "has_norms", "has_supervision")} == {
        "norms": 1, "supervision": 1, "has_norms": 1.0, "has_supervision": 1.0}  # fmt: skip
    assert mix[f"layer_{N}"] == 1 and mix[f"layer_{S}"] == 1
    assert sum(v for k, v in mix.items() if k.startswith("layer_")) == 2
    assert mix["lang_es"] == sum(h.chunk.language == "es" for h in (hits[0], hits[2]))
    assert layer_mix(hits, cfg, 1)["supervision"] == 0
    assert latency_summary([10, 20, 30, 40, 100]) == {"p50": 30, "p95": 100, "mean": 40}
    assert latency_summary([]) == {}


def test_cross_encoder_batches_by_length_and_restores_order() -> None:
    """CrossEncoderReranker.score with a stub tokenizer/model (no download)."""
    import torch

    from mifid_compass.retrieval.rerank import CrossEncoderReranker

    class Tok:
        def __call__(self, queries, passages, **kw):  # type: ignore[no-untyped-def]
            assert kw["truncation"] == "only_second" and kw["max_length"] == 16
            lengths = torch.tensor([[float(len(p))] for p in passages])

            class Enc(dict):  # type: ignore[type-arg]
                def to(self, device: str) -> "Enc":
                    return self

            return Enc(lengths=lengths)

    class Model:
        def __call__(self, lengths):  # type: ignore[no-untyped-def]
            class Out:
                logits = lengths * 2  # score = 2 * passage length

            return Out()

    r = object.__new__(CrossEncoderReranker)
    r.name, r.device, r.max_length, r.batch_size, r._torch = "stub", "cpu", 16, 2, torch
    r.tokenizer, r.model = Tok(), Model()
    passages = ["aaaa", "a", "aaaaaaa", "aa", "aaa"]
    assert r.score("q", passages) == [8.0, 2.0, 14.0, 4.0, 6.0]
