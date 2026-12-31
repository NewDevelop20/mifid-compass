"""Hybrid (dense + sparse) search over the index, with metadata filters.

Each retriever proposes `prefetch_k` candidates, fused with Reciprocal Rank Fusion
inside Qdrant. Matching children are returned together with their parent unit.

Usage:
    uv run python -m mifid_compass.retrieval.hybrid "¿Qué debe evaluar una empresa antes de
        recomendar un producto a un cliente minorista?" -k 5 [--layer level_1] [--mode dense]
"""

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from qdrant_client import QdrantClient, models

from mifid_compass.chunking.structural import Chunk
from mifid_compass.config import get_settings
from mifid_compass.index import store
from mifid_compass.index.docstore import DocStore
from mifid_compass.index.embedder import BGEM3Embedder, Embedder, Embedding


class SearchMode(StrEnum):
    HYBRID = "hybrid"
    DENSE = "dense"
    SPARSE = "sparse"


@dataclass
class SearchFilters:
    doc_ids: Sequence[str] = ()
    layers: Sequence[str] = ()
    languages: Sequence[str] = ()
    unit_kinds: Sequence[str] = ()
    regulations: Sequence[str] = ()
    statuses: Sequence[str] = ()

    def to_qdrant(self) -> models.Filter | None:
        must: list[models.Condition] = []
        fields = {
            "doc_id": self.doc_ids,
            "layer": self.layers,
            "language": self.languages,
            "unit_kind": self.unit_kinds,
            "regulation": self.regulations,
            "status": self.statuses,
        }
        for key, values in fields.items():
            if values:
                must.append(models.FieldCondition(key=key, match=models.MatchAny(any=list(values))))
        return models.Filter(must=must) if must else None


@dataclass
class Hit:
    chunk: Chunk
    score: float
    parent: Chunk | None = None
    # the other children of the same paragraphs ("apartados"), see retrieval.siblings
    siblings: list[Chunk] = field(default_factory=list)
    extra: dict[str, object] = field(default_factory=dict)


def _sparse(emb: dict[int, float]) -> models.SparseVector:
    return models.SparseVector(indices=list(emb.keys()), values=list(emb.values()))


def search(
    client: QdrantClient,
    collection: str,
    embedder: Embedder,
    query: str,
    k: int = 10,
    prefetch_k: int = 50,
    filters: SearchFilters | None = None,
    mode: SearchMode = SearchMode.HYBRID,
    docstore: DocStore | None = None,
    embedding: Embedding | None = None,
) -> list[Hit]:
    """Top-k children for `query`; pass `embedding` to reuse an already embedded query."""
    emb = embedding if embedding is not None else embedder.embed_query(query)
    flt = filters.to_qdrant() if filters else None
    if mode is SearchMode.DENSE:
        res = client.query_points(collection, query=emb.dense, using=store.DENSE, limit=k,
                                  query_filter=flt, with_payload=True)  # fmt: skip
    elif mode is SearchMode.SPARSE:
        res = client.query_points(collection, query=_sparse(emb.sparse), using=store.SPARSE,
                                  limit=k, query_filter=flt, with_payload=True)  # fmt: skip
    else:
        res = client.query_points(
            collection,
            prefetch=[
                models.Prefetch(query=emb.dense, using=store.DENSE, limit=prefetch_k, filter=flt),
                models.Prefetch(
                    query=_sparse(emb.sparse), using=store.SPARSE, limit=prefetch_k, filter=flt
                ),
            ],
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=k,
            with_payload=True,
        )
    hits = []
    for p in res.points:
        payload = dict(p.payload or {})
        payload.pop("text", None)
        payload.pop("content_hash", None)
        hits.append(Hit(chunk=Chunk.model_validate(payload), score=float(p.score)))
    if docstore is not None:
        parents = docstore.get([h.chunk.parent_id for h in hits if h.chunk.parent_id])
        for h in hits:
            h.parent = parents.get(h.chunk.parent_id or "")
    return hits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hybrid search over the MiFID Compass index.")
    parser.add_argument("query")
    parser.add_argument("-k", type=int, default=5)
    parser.add_argument("--mode", type=SearchMode, choices=list(SearchMode), default="hybrid")
    parser.add_argument("--doc", nargs="*", default=(), help="filter by document id")
    parser.add_argument("--layer", nargs="*", default=(), help="filter by layer")
    parser.add_argument("--lang", nargs="*", default=(), help="filter by language")
    args = parser.parse_args(argv)

    settings = get_settings()
    client = store.connect(settings.qdrant_url, settings.qdrant_path)
    docstore = DocStore(settings.docstore_path)
    embedder = BGEM3Embedder(settings.embedding_model)
    filters = SearchFilters(doc_ids=args.doc, layers=args.layer, languages=args.lang)
    hits = search(client, settings.qdrant_collection, embedder, args.query, k=args.k,
                  filters=filters, mode=args.mode, docstore=docstore)  # fmt: skip
    for i, h in enumerate(hits, 1):
        c = h.chunk
        print(f"{i}. [{h.score:.3f}] {c.doc_id} · {c.citation}  ({c.layer}, {c.language})")
        print(f"   {c.body[:220].replace(chr(10), ' ')}…")
    return 0


if __name__ == "__main__":
    sys.exit(main())
