"""Qdrant collection holding child chunks with a dense and a sparse named vector."""

import hashlib
import uuid
import warnings
from collections.abc import Sequence
from pathlib import Path

from qdrant_client import QdrantClient, models

from mifid_compass.chunking.structural import Chunk
from mifid_compass.index.embedder import Embedding

DENSE = "dense"
SPARSE = "sparse"
# Payload fields with a keyword index, usable as metadata filters.
FILTER_FIELDS = ("doc_id", "layer", "language", "unit_kind", "unit_id", "regulation", "status")
_NAMESPACE = uuid.UUID("6f1c2b4e-3d7a-4c3e-9a51-2f0d6c1e8b90")


def connect(url: str | None = None, path: Path | str | None = None) -> QdrantClient:
    """Qdrant server if `url` is given, otherwise embedded local mode stored at `path`."""
    if url:
        return QdrantClient(url=url)
    if path is None or str(path) == ":memory:":
        return QdrantClient(":memory:")
    Path(path).mkdir(parents=True, exist_ok=True)
    return QdrantClient(path=str(path))


def point_id(chunk_id: str) -> str:
    """Deterministic point id, so re-indexing a chunk overwrites it."""
    return str(uuid.uuid5(_NAMESPACE, chunk_id))


def content_hash(chunk: Chunk, model_name: str) -> str:
    return hashlib.sha256(f"{model_name}\n{chunk.text}".encode()).hexdigest()


def meta_hash(chunk: Chunk) -> str:
    """Hash of the metadata only: changes trigger a payload refresh, not re-embedding."""
    return hashlib.sha256(chunk.model_dump_json().encode()).hexdigest()


def _payload(chunk: Chunk, model_name: str) -> dict[str, object]:
    payload = chunk.model_dump(mode="json")
    payload["text"] = chunk.text
    payload["content_hash"] = content_hash(chunk, model_name)
    payload["meta_hash"] = meta_hash(chunk)
    return payload


def ensure_collection(client: QdrantClient, name: str, dim: int, recreate: bool = False) -> None:
    if recreate and client.collection_exists(name):
        client.delete_collection(name)
    if client.collection_exists(name):
        info = client.get_collection(name)
        vectors = info.config.params.vectors
        size = vectors[DENSE].size if isinstance(vectors, dict) else None
        if size != dim:
            raise ValueError(
                f"Collection {name!r} has dense size {size}, embedder produces {dim}; "
                "rebuild with --recreate"
            )
        return
    client.create_collection(
        name,
        vectors_config={DENSE: models.VectorParams(size=dim, distance=models.Distance.COSINE)},
        sparse_vectors_config={SPARSE: models.SparseVectorParams()},
    )
    with warnings.catch_warnings():
        # embedded (local) Qdrant filters by scanning and warns that indexes are no-ops
        warnings.filterwarnings("ignore", message="Payload indexes have no effect")
        for field in FILTER_FIELDS:
            client.create_payload_index(name, field, models.PayloadSchemaType.KEYWORD)


def existing_hashes(
    client: QdrantClient, name: str, doc_ids: Sequence[str]
) -> dict[str, tuple[str, str]]:
    """chunk_id -> (content_hash, meta_hash) for points already indexed for these documents."""
    flt = models.Filter(
        must=[models.FieldCondition(key="doc_id", match=models.MatchAny(any=list(doc_ids)))]
    )
    out: dict[str, tuple[str, str]] = {}
    offset = None
    while True:
        points, offset = client.scroll(
            name, scroll_filter=flt, limit=512, offset=offset,
            with_payload=["chunk_id", "content_hash", "meta_hash"], with_vectors=False,
        )  # fmt: skip
        for p in points:
            payload = p.payload or {}
            out[str(payload["chunk_id"])] = (
                str(payload.get("content_hash", "")),
                str(payload.get("meta_hash", "")),
            )
        if offset is None:
            return out


def upsert(
    client: QdrantClient,
    name: str,
    chunks: Sequence[Chunk],
    embeddings: Sequence[Embedding],
    model_name: str,
) -> None:
    points = []
    for chunk, emb in zip(chunks, embeddings, strict=True):
        payload = _payload(chunk, model_name)
        points.append(
            models.PointStruct(
                id=point_id(chunk.chunk_id),
                vector={
                    DENSE: emb.dense,
                    SPARSE: models.SparseVector(
                        indices=list(emb.sparse.keys()), values=list(emb.sparse.values())
                    ),
                },
                payload=payload,
            )
        )
    client.upsert(name, points=points, wait=True)


def refresh_payload(
    client: QdrantClient, name: str, chunks: Sequence[Chunk], model_name: str
) -> None:
    """Rewrite metadata of unchanged points (no re-embedding), e.g. after manifest edits."""
    for chunk in chunks:
        client.overwrite_payload(
            name, payload=_payload(chunk, model_name), points=[point_id(chunk.chunk_id)]
        )


def delete_chunks(client: QdrantClient, name: str, chunk_ids: Sequence[str]) -> None:
    if chunk_ids:
        client.delete(
            name, points_selector=models.PointIdsList(points=[point_id(c) for c in chunk_ids])
        )
