"""Retrieval smoke test: a few questions with a known expected source.

Not the evaluation set (see the README's golden-set plan): the expected sets are narrow
(mostly articles), so a relevant ESMA Q&A ranked first still counts as a miss. It checks
that the index works end to end and compares dense / sparse / hybrid retrieval.

Usage:
    uv run python -m mifid_compass.eval.smoke
"""

import time

from qdrant_client import QdrantClient

from mifid_compass.config import get_settings
from mifid_compass.index import store
from mifid_compass.index.embedder import BGEM3Embedder, Embedder
from mifid_compass.retrieval.hybrid import SearchMode, search

QUERIES = [
    # (query, acceptable (doc_id, unit_id) pairs)
    (
        "¿Qué debe evaluar una empresa antes de recomendar un producto a un cliente minorista?",
        {("mifid2-en", "art-25"), ("mifid2-es", "art-25"), ("ley-6-2023-es", "art-204")},
    ),
    (
        "Can a firm receive inducements when providing independent investment advice?",
        {
            ("mifid2-en", "art-24"),
            ("mifid2-es", "art-24"),
            ("dd-2017-593-en", "art-12"),
            ("ley-6-2023-es", "art-216"),
        },
    ),
    (
        "¿Qué información sobre costes y gastos hay que dar al cliente"
        " antes de prestar el servicio?",
        {("mifid2-en", "art-24"), ("mifid2-es", "art-24"), ("ley-6-2023-es", "art-211")},
    ),
    (
        "What is a target market under product governance?",
        {("dd-2017-593-en", "art-9"), ("dd-2017-593-en", "art-10")},
    ),
    (
        "execution-only services non-complex instruments appropriateness exemption",
        {("mifid2-en", "art-25"), ("mifid2-es", "art-25"), ("ley-6-2023-es", "art-207")},
    ),
]


def main() -> int:
    settings = get_settings()
    client = store.connect(settings.qdrant_url, settings.qdrant_path)
    embedder = BGEM3Embedder(settings.embedding_model)
    print("points:", client.count(settings.qdrant_collection).count)
    for mode in (SearchMode.DENSE, SearchMode.SPARSE, SearchMode.HYBRID):
        run_mode(client, settings.qdrant_collection, embedder, mode)
    return 0


def run_mode(client: QdrantClient, collection: str, embedder: Embedder, mode: SearchMode) -> None:
    found = 0
    for q, expected in QUERIES:
        t = time.perf_counter()
        hits = search(client, collection, embedder, q, k=10, mode=mode)
        ms = (time.perf_counter() - t) * 1000
        ranks = [i for i, h in enumerate(hits, 1) if (h.chunk.doc_id, h.chunk.unit_id) in expected]
        found += bool(ranks)
        if mode is SearchMode.HYBRID:
            print(f"\n[{ms:.0f} ms] {q}\n  first expected rank: {ranks[0] if ranks else '-'}")
            for i, h in enumerate(hits[:5], 1):
                print(f"  {i}. {h.chunk.doc_id:34s} {h.chunk.citation:22s} {h.chunk.body[:70]!r}")
    print(f"{mode.value:7s}: expected source in top-10 for {found}/{len(QUERIES)} queries")


if __name__ == "__main__":
    raise SystemExit(main())
