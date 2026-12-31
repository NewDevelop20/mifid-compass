"""SQLite store of every chunk (parents and children), keyed by `chunk_id`.

Qdrant only holds children (what is searched). Parents - whole articles, guideline
sections, Q&A pairs - are fetched from here when a child matches (parent-child retrieval).
"""

import sqlite3
from collections.abc import Iterable, Sequence
from pathlib import Path

from mifid_compass.chunking.structural import Chunk

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id TEXT PRIMARY KEY,
    doc_id   TEXT NOT NULL,
    role     TEXT NOT NULL,
    body     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id);
"""


def child_position(chunk: Chunk) -> int:
    """Position of a child in its unit: 4 for "mifid2-es:art-25#4"."""
    return int(chunk.chunk_id.rsplit("#", 1)[1])


class DocStore:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # The API opens the store in its start-up thread and reads it from FastAPI's worker
        # threads; AskService serialises the requests with a lock.
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.executescript(_SCHEMA)

    def replace_documents(self, doc_ids: Iterable[str], chunks: Sequence[Chunk]) -> None:
        """Atomically replace all chunks of the given documents."""
        with self._db:
            for doc_id in set(doc_ids):
                self._db.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            self._db.executemany(
                "INSERT INTO chunks (chunk_id, doc_id, role, body) VALUES (?, ?, ?, ?)",
                [(c.chunk_id, c.doc_id, c.role.value, c.model_dump_json()) for c in chunks],
            )

    def get(self, chunk_ids: Sequence[str]) -> dict[str, Chunk]:
        if not chunk_ids:
            return {}
        marks = ",".join("?" * len(chunk_ids))
        rows = self._db.execute(
            f"SELECT chunk_id, body FROM chunks WHERE chunk_id IN ({marks})", list(chunk_ids)
        ).fetchall()
        return {cid: Chunk.model_validate_json(body) for cid, body in rows}

    def children(self, parent_id: str) -> list[Chunk]:
        """Every child of a parent, in document order."""
        prefix = f"{parent_id}#"  # child ids are "<parent_id>#<n>"
        rows = self._db.execute(
            "SELECT body FROM chunks WHERE role = 'child' AND chunk_id >= ? AND chunk_id < ?",
            (prefix, f"{parent_id}$"),  # "$" follows "#": a range the primary key can serve
        ).fetchall()
        return sorted((Chunk.model_validate_json(body) for (body,) in rows), key=child_position)

    def all(self) -> list[Chunk]:
        rows = self._db.execute("SELECT body FROM chunks ORDER BY chunk_id").fetchall()
        return [Chunk.model_validate_json(body) for (body,) in rows]

    def count(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])

    def close(self) -> None:
        self._db.close()
