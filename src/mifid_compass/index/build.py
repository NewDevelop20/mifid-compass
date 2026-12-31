"""Build (or incrementally update) the search index from parsed documents.

Pipeline per document in `data/processed/`:
  held-out Q&As removed (frozen split in eval/golden/holdout.yaml, see eval.split)
  -> chunking: structural parent-child (default) or the fixed-size baseline, with the
     token budget measured by the embedder's tokenizer
  -> all chunks into the collection's SQLite docstore (parents are served from there)
  -> children embedded (dense + sparse) and upserted into Qdrant.

The holdout is applied by default so no index used for evaluation can contain a golden
question or its answer. `--no-holdout` indexes everything: demo use only.

Children whose text and model are unchanged (same content hash) are not re-embedded;
children that disappeared are deleted. Re-running after editing one source only
re-embeds what changed.

Usage:
    uv run python -m mifid_compass.index.build [--scope core|all] [--only ID ...] [--recreate]
        [--chunker structural|fixed] [--collection NAME] [--no-holdout]
"""

import argparse
import logging
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from qdrant_client import QdrantClient

from mifid_compass.chunking.structural import (
    Chunk,
    ChunkingConfig,
    ChunkRole,
    chunk_document,
    fixed_size_chunks,
)
from mifid_compass.config import Settings, get_settings
from mifid_compass.eval.config import load_eval_config
from mifid_compass.eval.holdout import apply_holdout, load_holdout
from mifid_compass.eval.schema import Holdout
from mifid_compass.index import store
from mifid_compass.index.docstore import DocStore
from mifid_compass.index.embedder import BGEM3Embedder, Embedder, HashingEmbedder
from mifid_compass.ingest.manifest import IndexScope, load_manifest
from mifid_compass.ingest.schema import LegalDocument

log = logging.getLogger(__name__)


@dataclass
class BuildStats:
    documents: int = 0
    parents: int = 0
    children: int = 0
    embedded: int = 0
    unchanged: int = 0
    refreshed: int = 0  # unchanged text, metadata rewritten
    excluded_units: int = 0  # held-out units removed before chunking
    deleted: int = 0
    seconds: float = 0.0


def load_documents(
    processed_dir: Path,
    only: set[str] | None = None,
    allowed: set[str] | None = None,
) -> list[LegalDocument]:
    """Parsed documents, optionally limited to `only` ids and to ids `allowed` by scope."""
    docs = []
    for path in sorted(processed_dir.glob("*.json")):
        if (only and path.stem not in only) or (allowed is not None and path.stem not in allowed):
            continue
        docs.append(LegalDocument.model_validate_json(path.read_text(encoding="utf-8")))
    return docs


Chunker = Literal["structural", "fixed"]


def ids_in_scope(settings: Settings, scope: str) -> set[str]:
    """Manifest ids to index: 'core' (v1 scope) or 'all' (core + extended)."""
    wanted = {IndexScope.CORE} if scope == "core" else {IndexScope.CORE, IndexScope.EXTENDED}
    return {s.id for s in load_manifest(settings.manifest_path).sources if s.index_scope in wanted}


def build_index(
    docs: Sequence[LegalDocument],
    embedder: Embedder,
    client: QdrantClient,
    docstore: DocStore,
    collection: str,
    cfg: ChunkingConfig | None = None,
    recreate: bool = False,
    embed_batch: int = 64,
    holdout: Holdout | None = None,
    chunker: Chunker = "structural",
) -> BuildStats:
    """Index `docs` into `collection`, excluding the units listed in `holdout`."""
    started = time.perf_counter()
    cfg = cfg or ChunkingConfig()
    stats = BuildStats(documents=len(docs))
    store.ensure_collection(client, collection, embedder.dim, recreate=recreate)

    for original, doc in zip(docs, apply_holdout(docs, holdout), strict=True):
        excluded = len(original.units) - len(doc.units)
        stats.excluded_units += excluded
        if excluded:
            log.info("%s: %d held-out units excluded", doc.doc_id, excluded)
        if chunker == "fixed":
            chunks = fixed_size_chunks(doc, size=cfg.max_tokens, count=embedder.count_tokens)
        else:
            chunks = chunk_document(doc, cfg, count=embedder.count_tokens)
        children = [c for c in chunks if c.role is ChunkRole.CHILD]
        stats.parents += len(chunks) - len(children)
        stats.children += len(children)
        docstore.replace_documents([doc.doc_id], chunks)

        indexed = store.existing_hashes(client, collection, [doc.doc_id])
        todo: list[Chunk] = []
        refresh: list[Chunk] = []
        for c in children:
            content, meta = indexed.get(c.chunk_id, ("", ""))
            if content != store.content_hash(c, embedder.name):
                todo.append(c)
            elif meta != store.meta_hash(c):
                refresh.append(c)
        stale = sorted(set(indexed) - {c.chunk_id for c in children})
        store.delete_chunks(client, collection, stale)
        store.refresh_payload(client, collection, refresh, embedder.name)
        stats.deleted += len(stale)
        stats.refreshed += len(refresh)
        stats.unchanged += len(children) - len(todo)

        t0 = time.perf_counter()
        for start in range(0, len(todo), embed_batch):
            batch = todo[start : start + embed_batch]
            embeddings = embedder.embed_documents([c.text for c in batch])
            store.upsert(client, collection, batch, embeddings, embedder.name)
            stats.embedded += len(batch)
        if todo:
            rate = len(todo) / max(time.perf_counter() - t0, 1e-9)
            log.info(
                "%s: embedded %d children (%.1f/s), %d unchanged, %d deleted",
                doc.doc_id, len(todo), rate, len(children) - len(todo), len(stale),
            )  # fmt: skip
        else:
            log.info("%s: up to date (%d children)", doc.doc_id, len(children))

    stats.seconds = time.perf_counter() - started
    return stats


def make_embedder(kind: str, settings: Settings) -> Embedder:
    if kind == "hashing":
        return HashingEmbedder()
    return BGEM3Embedder(settings.embedding_model)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the Qdrant index from data/processed.")
    parser.add_argument("--only", nargs="*", help="document ids to (re)index")
    parser.add_argument("--recreate", action="store_true", help="drop and rebuild the collection")
    parser.add_argument("--embedder", choices=["bge-m3", "hashing"], default="bge-m3")
    parser.add_argument("--max-tokens", type=int, default=ChunkingConfig().max_tokens)
    parser.add_argument(
        "--scope", choices=["core", "all"], default="core",
        help="core = v1 scope (MiFID II investor protection); all = also extended sources",
    )  # fmt: skip
    parser.add_argument(
        "--chunker", choices=["structural", "fixed"], default="structural",
        help="structural parent-child chunks (default) or the fixed-size baseline",
    )  # fmt: skip
    parser.add_argument(
        "--collection", default=None,
        help="Qdrant collection (default: MIFID_QDRANT_COLLECTION; "
        "'<that>_fixed' with --chunker fixed)",
    )  # fmt: skip
    parser.add_argument(
        "--no-holdout", action="store_true",
        help="also index held-out Q&As - for the demo only, never for evaluation",
    )  # fmt: skip
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    settings = get_settings()
    docs = load_documents(
        settings.processed_dir,
        set(args.only) if args.only else None,
        ids_in_scope(settings, args.scope),
    )
    if not docs:
        log.error("no parsed documents: run `python -m mifid_compass.ingest.parse` first")
        return 1

    holdout: Holdout | None = None
    if args.no_holdout:
        log.warning(
            "--no-holdout: held-out golden Q&As WILL be indexed. Use this collection for the "
            "demo only - never to evaluate (its metrics would be inflated by leakage)."
        )
    else:
        holdout_path = load_eval_config(settings.eval_config_path).holdout_path
        holdout = load_holdout(holdout_path)
        if holdout is None:
            log.warning("no holdout split at %s: nothing excluded (run eval.split first)",
                        holdout_path)  # fmt: skip

    collection = args.collection or (
        f"{settings.qdrant_collection}_fixed"
        if args.chunker == "fixed"
        else settings.qdrant_collection
    )
    log.info("collection %s (chunker: %s)", collection, args.chunker)
    embedder = make_embedder(args.embedder, settings)
    client = store.connect(settings.qdrant_url, settings.qdrant_path)
    docstore = DocStore(settings.docstore_for(collection))
    cfg = ChunkingConfig(max_tokens=args.max_tokens)
    stats = build_index(docs, embedder, client, docstore, collection, cfg, recreate=args.recreate,
                        holdout=holdout, chunker=args.chunker)  # fmt: skip
    log.info("done: %s", stats)
    client.close()
    docstore.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
