# ADR 0004 — Hybrid index: bge-m3 (dense + sparse) in Qdrant, parents in SQLite

- **Status:** accepted
- **Date:** 2026-11-04

## Context

Users ask in Spanish about texts written in English (and vice versa), and legal queries
mix semantic intent ("what must a firm assess before advising") with exact terms
("Article 25(2)", "inducements", "ESMA35-43-3172"). Dense retrieval handles the first,
lexical retrieval the second. The corpus is small (~2.9k child chunks, 9 documents).

## Decision

- **Embeddings: BAAI/bge-m3**, one forward pass yields both a multilingual dense vector
  (1024-d, CLS, L2-normalised) and learned sparse lexical weights (ReLU over a linear
  head, max-pooled per token). Implemented directly on `transformers` + CPU `torch`
  (`index/embedder.py`) instead of FlagEmbedding, to avoid its extra dependencies.
  Chunk budgets are measured with the same tokenizer.
- **Vector store: Qdrant** with two named vectors per point (`dense`, cosine; `sparse`)
  and keyword payload indexes (`doc_id`, `layer`, `language`, `unit_kind`, `unit_id`)
  for metadata filters. Hybrid search = one prefetch per vector fused with RRF inside
  Qdrant (`retrieval/hybrid.py`).
- **Embedded vs. server:** without `MIFID_QDRANT_URL` the client runs in embedded mode
  (`data/index/qdrant`), so tests, CI and a laptop need no Docker; with it, the same code
  uses the docker compose server (needed for real payload indexes and larger corpora).
- **Only children are indexed.** Parents (whole articles, guideline sections, Q&A pairs)
  live in a SQLite docstore and are attached to hits for generation.
- **Incremental builds:** point ids are UUIDv5 of `chunk_id`; each point stores a hash of
  model name + text. Rebuilds embed only new/changed children and delete stale ones.

## Consequences

- CPU indexing of the full corpus takes ~25 min (~2 chunks/s on 4 cores); query
  embedding is ~0.3 s. A GPU or ONNX export would cut both if needed.
- Embedded Qdrant scans for filters (indexes are no-ops there) - fine at this size.
- Swapping the embedding model changes every content hash, so a rebuild re-embeds all
  (and a different dimension requires `--recreate`).
