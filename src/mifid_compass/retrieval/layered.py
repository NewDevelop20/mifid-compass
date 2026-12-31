"""Layered retrieval: keep norms and supervisory texts both in the top results.

The answer generator needs *norms* to cite (level 1 and 2 acts, national law) and
*supervisory* texts to interpret them (ESMA guidelines, ESMA / CNMV Q&As). In a single
ranking, Q&As phrased like the question tend to take every top position. Strategies
(configs/retrieval.yaml, ADR 0007):

- ``baseline``: the plain search (`retrieval.hybrid.search`).
- ``quota``: one search of `candidates` hits; in the first `k` *units* every group gets at
  least its minimum, otherwise the score order is kept. A group short of candidates is
  topped up with a search filtered to its layers.
- ``layer_rrf``: one search per group (filtered to its layers), fused with weighted
  Reciprocal Rank Fusion over unit ranks: score = Σ_g w_g / (k_rrf + rank_g).

Quotas and ranks count distinct units (doc_id, unit_id), not chunks: three chunks of one
article are one norm. The chunks of a unit stay together, in rank order of the unit.

Optional cross-encoder reranking (`rerank`, retrieval/rerank.py) is applied either to
the final list (``after_fusion``) or inside each group before combining (``per_layer``).
"""

from collections.abc import Sequence
from dataclasses import replace
from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, model_validator
from qdrant_client import QdrantClient

from mifid_compass.index.docstore import DocStore
from mifid_compass.index.embedder import Embedder
from mifid_compass.ingest.manifest import Layer
from mifid_compass.retrieval.bilingual import BilingualConfig, QueryTranslator, fuse_bilingual
from mifid_compass.retrieval.citations import CitationLookup, CitationsConfig
from mifid_compass.retrieval.graph import ExpansionConfig, GraphExpander
from mifid_compass.retrieval.hybrid import Hit, SearchFilters, SearchMode, search
from mifid_compass.retrieval.rerank import Reranker, rerank

UnitKey = tuple[str, str]


class Strategy(StrEnum):
    BASELINE = "baseline"
    QUOTA = "quota"
    LAYER_RRF = "layer_rrf"


class RerankPosition(StrEnum):
    AFTER_FUSION = "after_fusion"  # rerank the combined list
    PER_LAYER = "per_layer"  # rerank each group's candidates, then combine


class QuotaConfig(BaseModel):
    k: int = Field(default=10, gt=0)  # units the minimums apply to
    min: dict[str, int] = Field(default_factory=lambda: {"norms": 6, "supervision": 4})
    candidates: int = Field(default=50, gt=0)  # chunks fetched by the single search


class LayerRRFConfig(BaseModel):
    k_rrf: int = Field(default=60, gt=0)
    per_group_k: int = Field(default=50, gt=0)  # chunks fetched per group
    weights: dict[str, float] = Field(default_factory=lambda: {"norms": 1.0, "supervision": 1.0})


class RerankConfig(BaseModel):
    enabled: bool = False
    top_n: int = Field(default=30, gt=0)  # candidates rescored by the cross-encoder
    position: RerankPosition = RerankPosition.AFTER_FUSION
    max_length: int = Field(default=512, gt=0)
    batch_size: int = Field(default=8, gt=0)


class RetrievalConfig(BaseModel):
    strategy: Strategy = Strategy.BASELINE
    groups: dict[str, list[Layer]] = Field(
        default_factory=lambda: {
            "norms": [Layer.LEVEL_1, Layer.LEVEL_2, Layer.NATIONAL],
            "supervision": [Layer.LEVEL_3_GUIDELINES, Layer.LEVEL_3_QA],
        }
    )
    quota: QuotaConfig = Field(default_factory=QuotaConfig)
    layer_rrf: LayerRRFConfig = Field(default_factory=LayerRRFConfig)
    rerank: RerankConfig = Field(default_factory=RerankConfig)
    citations: CitationsConfig = Field(default_factory=CitationsConfig)
    expansion: ExpansionConfig = Field(default_factory=ExpansionConfig)
    bilingual: BilingualConfig = Field(default_factory=BilingualConfig)

    @model_validator(mode="after")
    def _check(self) -> "RetrievalConfig":
        layers = [layer for ls in self.groups.values() for layer in ls]
        if len(layers) != len(set(layers)):
            raise ValueError("a layer belongs to more than one group")
        missing = set(Layer) - set(layers)
        if missing:
            raise ValueError(f"layers without a group: {sorted(m.value for m in missing)}")
        for name, mapping in (("quota.min", self.quota.min),
                              ("layer_rrf.weights", self.layer_rrf.weights)):  # fmt: skip
            unknown = set(mapping) - set(self.groups)
            if unknown:
                raise ValueError(f"{name} names unknown groups: {sorted(unknown)}")
        if sum(self.quota.min.values()) > self.quota.k:
            raise ValueError("the quota minimums add up to more than quota.k")
        return self

    def group_of(self, layer: str) -> str:
        for name, layers in self.groups.items():
            if layer in layers:
                return name
        raise KeyError(layer)

    def describe(self) -> str:
        """Short name for reports and the ablation table: 'quota', 'layer_rrf+rerank30'."""
        name = self.strategy.value
        if self.rerank.enabled:
            name += f"+rerank{self.rerank.top_n}"
            if self.strategy is not Strategy.BASELINE:
                name += (
                    "-fused" if self.rerank.position is RerankPosition.AFTER_FUSION else "-layer"
                )
        if self.bilingual.enabled:
            name += "+bilingual"
        if self.citations.enabled:
            name += "+cited"
        if self.expansion.enabled:
            name += f"+graph{self.expansion.seeds}x{self.expansion.max_added}"
            if self.expansion.target_layers is not None:
                name += "-" + "/".join(la.value for la in self.expansion.target_layers)
        if self.strategy is not Strategy.BASELINE and list(self.groups) != ["norms", "supervision"]:
            name += f"[{'/'.join(self.groups)}]"
        return name


def load_retrieval_config(path: Path | None) -> RetrievalConfig:
    if path is None or not path.exists():
        return RetrievalConfig()
    with path.open(encoding="utf-8") as f:
        return RetrievalConfig.model_validate(yaml.safe_load(f) or {})


# --- unit-level helpers ----------------------------------------------------------------------


def _key(hit: Hit) -> UnitKey:
    return hit.chunk.doc_id, hit.chunk.unit_id


def group_units(hits: Sequence[Hit]) -> list[list[Hit]]:
    """Hits grouped by unit, units in order of their first hit."""
    units: dict[UnitKey, list[Hit]] = {}
    for h in hits:
        units.setdefault(_key(h), []).append(h)
    return list(units.values())


def _flatten(units: Sequence[Sequence[Hit]]) -> list[Hit]:
    return [h for unit in units for h in unit]


def quota_order(
    units: Sequence[list[Hit]], group_of: dict[UnitKey, str], minimums: dict[str, int], k: int
) -> list[list[Hit]]:
    """Units reordered so that the first k hold at least `minimums[g]` of every group.

    Greedy in score order: a unit is taken unless the free slots left are all needed by
    groups still under their minimum, in which case the best unit of those groups is.
    """
    remaining = list(units)
    need = dict(minimums)
    out: list[list[Hit]] = []
    while remaining and len(out) < k:
        deficit = sum(max(0, n) for n in need.values())
        pick = 0
        if deficit >= k - len(out):
            pick = next(
                (i for i, u in enumerate(remaining) if need.get(group_of[_key(u[0])], 0) > 0), 0
            )
        unit = remaining.pop(pick)
        g = group_of[_key(unit[0])]
        need[g] = need.get(g, 0) - 1
        out.append(unit)
    return out + remaining


def rrf_fuse(
    ranked_groups: dict[str, list[list[Hit]]], weights: dict[str, float], k_rrf: int
) -> list[list[Hit]]:
    """Weighted RRF of unit rankings; a unit's chunks come from the list that ranked it best."""
    scores: dict[UnitKey, float] = {}
    best: dict[UnitKey, tuple[int, list[Hit]]] = {}
    for g, units in ranked_groups.items():
        w = weights.get(g, 1.0)
        for rank, unit in enumerate(units, 1):
            key = _key(unit[0])
            scores[key] = scores.get(key, 0.0) + w / (k_rrf + rank)
            if key not in best or rank < best[key][0]:
                best[key] = (rank, unit)
    order = sorted(scores, key=lambda key: (-scores[key], best[key][0]))
    return [[replace(h, score=scores[key]) for h in best[key][1]] for key in order]


# --- retrieval -------------------------------------------------------------------------------


def _with_layers(filters: SearchFilters | None, layers: Sequence[str]) -> SearchFilters:
    base = filters or SearchFilters()
    allowed = [lay for lay in layers if not base.layers or lay in base.layers]
    return replace(base, layers=allowed or ["__none__"])


def retrieve(
    client: QdrantClient,
    collection: str,
    embedder: Embedder,
    query: str,
    cfg: RetrievalConfig,
    k: int = 10,
    mode: SearchMode = SearchMode.HYBRID,
    filters: SearchFilters | None = None,
    docstore: DocStore | None = None,
    reranker: Reranker | None = None,
    citations: CitationLookup | None = None,
    expander: GraphExpander | None = None,
    translator: QueryTranslator | None = None,
) -> list[Hit]:
    """Up to `k` chunks for `query`: strategy (+ reranking), cited provisions on top, then
    the units the first results cite (reference graph)."""
    hits = _strategy_hits(client, collection, embedder, query, cfg, k, mode, filters,
                          docstore, reranker)  # fmt: skip
    if cfg.bilingual.enabled:
        if translator is None:
            raise ValueError("bilingual.enabled needs a QueryTranslator")
        translated, _ = translator.translate(query)
        if translated.strip() and translated.strip() != query.strip():
            other = _strategy_hits(client, collection, embedder, translated, cfg, k, mode,
                                   filters, docstore, reranker)  # fmt: skip
            act_of = citations.act_map() if citations is not None else {}
            hits = fuse_bilingual({"original": hits, "translated": other}, act_of,
                                  cfg.bilingual.weights, cfg.bilingual.k_rrf)[:k]  # fmt: skip
    if cfg.citations.enabled:
        if citations is None:
            raise ValueError("citations.enabled needs a CitationLookup")
        cited = citations.lookup(client, collection, query)
        if cited:
            if docstore is not None:
                parents = docstore.get([h.chunk.parent_id for h in cited if h.chunk.parent_id])
                for h in cited:
                    h.parent = parents.get(h.chunk.parent_id or "")
            hits = citations.prepend(cited, hits, k)
    if cfg.expansion.enabled:
        if expander is None:
            raise ValueError("expansion.enabled needs a GraphExpander")
        hits = expander.expand(client, collection, hits)[:k]
    return hits


def _strategy_hits(
    client: QdrantClient,
    collection: str,
    embedder: Embedder,
    query: str,
    cfg: RetrievalConfig,
    k: int,
    mode: SearchMode,
    filters: SearchFilters | None,
    docstore: DocStore | None,
    reranker: Reranker | None,
) -> list[Hit]:
    """Up to `k` chunks with the configured strategy (and reranking)."""
    if cfg.rerank.enabled and reranker is None:
        raise ValueError("rerank.enabled needs a reranker")
    rr = reranker if cfg.rerank.enabled else None
    emb = embedder.embed_query(query)

    def run(limit: int, flt: SearchFilters | None) -> list[Hit]:
        return search(client, collection, embedder, query, k=limit, prefetch_k=max(50, limit),
                      filters=flt, mode=mode, docstore=docstore, embedding=emb)  # fmt: skip

    per_layer = rr is not None and cfg.rerank.position is RerankPosition.PER_LAYER
    if cfg.strategy is Strategy.BASELINE:
        hits = run(max(k, cfg.rerank.top_n if rr else k), filters)
        if rr is not None:
            hits = rerank(query, hits, rr, cfg.rerank.top_n)
        return hits[:k]

    if cfg.strategy is Strategy.QUOTA:
        hits = run(max(k, cfg.quota.candidates), filters)
        group_of = {_key(h): cfg.group_of(h.chunk.layer) for h in hits}
        units = group_units(hits)
        for g, minimum in cfg.quota.min.items():
            have = sum(1 for u in units if group_of[_key(u[0])] == g)
            if have < minimum:  # top up a group the single search under-represents
                extra = run(cfg.quota.candidates, _with_layers(filters, cfg.groups[g]))
                known = {_key(u[0]) for u in units}
                for unit in group_units(extra):
                    if _key(unit[0]) not in known:
                        units.append(unit)
                        group_of[_key(unit[0])] = g
        if per_layer and rr is not None:
            # rescore the top_n candidates of every group separately; cross-encoder scores
            # are comparable across groups, so the rescored heads are merged by score
            # (the unscored tails follow), then the quota is applied on the new order
            heads: list[Hit] = []
            tails: list[Hit] = []
            for g in cfg.groups:
                mine = _flatten([u for u in units if group_of[_key(u[0])] == g])
                reranked = rerank(query, mine, rr, cfg.rerank.top_n)
                heads += reranked[: cfg.rerank.top_n]
                tails += reranked[cfg.rerank.top_n :]
            heads.sort(key=lambda h: -h.score)
            units = group_units(heads + tails)
        ordered = quota_order(units, group_of, cfg.quota.min, cfg.quota.k)
        hits = _flatten(ordered)
        if rr is not None and not per_layer:
            reranked = rerank(query, hits, rr, cfg.rerank.top_n)
            hits = _flatten(quota_order(group_units(reranked), group_of, cfg.quota.min,
                                        cfg.quota.k))  # fmt: skip
        return hits[:k]

    # layer_rrf
    ranked: dict[str, list[list[Hit]]] = {}
    for g, layers in cfg.groups.items():
        hits = run(cfg.layer_rrf.per_group_k, _with_layers(filters, layers))
        if per_layer and rr is not None:
            hits = rerank(query, hits, rr, cfg.rerank.top_n)
        ranked[g] = group_units(hits)
    fused = _flatten(rrf_fuse(ranked, cfg.layer_rrf.weights, cfg.layer_rrf.k_rrf))
    if rr is not None and not per_layer:
        fused = rerank(query, fused, rr, cfg.rerank.top_n)
    return fused[:k]
