"""Direct lookup of the provisions a query cites.

A question that names a provision ("Article 62(2) of the MiFID II Delegated Regulation",
"artículo 25 de MiFID II") is asking about that provision: semantic search may still rank
it low, because the question quotes or paraphrases only part of it. The citation is
resolved with the shared extractor (`mifid_compass.references`, the acts and aliases of
configs/eval.yaml), the unit is fetched from the collection by (doc_id, unit_id), and it
is placed at the top of the results; search hits of the same unit are dropped so it does
not appear twice.

- Language: an act with several language versions (mifid2-en / mifid2-es) is fetched in
  the language of the query when that version is indexed, else in any.
- Paragraphs: when the citation names one ("62(2)"), the children covering it come first;
  at most `max_chunks_per_unit` children per cited unit.
- Only what is indexed can be returned: a held-out unit is never looked up into an
  evaluation index (the lookup reads the collection, not the documents).
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field
from qdrant_client import QdrantClient, models

from mifid_compass.chunking.structural import Chunk
from mifid_compass.references import Act, Reference, ReferenceExtractor, load_acts
from mifid_compass.retrieval.hybrid import Hit

UnitKey = tuple[str, str]  # (act, unit_id)

_SPANISH_RE = re.compile(r"[áéíóúñ¿¡]|\b(?:art[ií]culo|del|de la|qué|cómo|cuál)\b", re.I)


class CitationsConfig(BaseModel):
    enabled: bool = False
    acts_config: Path = Path("configs/eval.yaml")  # where the `acts` block lives
    max_chunks_per_unit: int = Field(default=3, gt=0)


def query_language(query: str) -> str:
    return "es" if _SPANISH_RE.search(query) else "en"


@dataclass
class CitationLookup:
    acts: dict[str, Act]
    max_chunks_per_unit: int = 3

    def __post_init__(self) -> None:
        self.extractor = ReferenceExtractor(self.acts)
        self._act_of = {d: act for act, spec in self.acts.items() for d in spec.doc_ids}

    @classmethod
    def from_config(cls, cfg: CitationsConfig) -> "CitationLookup":
        return cls(load_acts(cfg.acts_config), cfg.max_chunks_per_unit)

    def act_map(self) -> dict[str, str]:
        """doc_id -> act, for the documents of the configured acts."""
        return dict(self._act_of)

    def act_of(self, doc_id: str) -> str:
        return self._act_of.get(doc_id, doc_id)

    def cited(self, query: str) -> list[Reference]:
        """Provisions of the corpus cited in the query, in order, one per unit."""
        seen: set[UnitKey] = set()
        out: list[Reference] = []
        for ref in self.extractor.extract(query).resolved:
            if (ref.act, ref.unit_id) not in seen:
                seen.add((ref.act, ref.unit_id))
                out.append(ref)
        return out

    def lookup(self, client: QdrantClient, collection: str, query: str) -> list[Hit]:
        """Children of every cited unit, cited order, best language and paragraph first."""
        lang = query_language(query)
        refs = self.cited(query)
        paragraphs: dict[UnitKey, set[str]] = {}
        for r in self.extractor.extract(query).resolved:
            if r.paragraph:
                paragraphs.setdefault((r.act, r.unit_id), set()).add(r.paragraph.split(".")[0])
        hits: list[Hit] = []
        for ref in refs:
            chunks = fetch_unit_chunks(client, collection, self.acts[ref.act].doc_ids, ref.unit_id)
            if not chunks:
                continue
            langs = {c.language for c in chunks}
            chosen = [c for c in chunks if c.language == (lang if lang in langs else c.language)]
            if lang not in langs:
                first_doc = chosen[0].doc_id
                chosen = [c for c in chosen if c.doc_id == first_doc]
            wanted = paragraphs.get((ref.act, ref.unit_id), set())
            chosen.sort(key=lambda c: (not (wanted & set(c.paragraph_refs)), chunk_order(c)))
            hits += [Hit(chunk=c, score=float("inf"), extra={"cited": ref.citation})
                     for c in chosen[: self.max_chunks_per_unit]]  # fmt: skip
        return hits

    def prepend(self, cited: Sequence[Hit], hits: Sequence[Hit], k: int) -> list[Hit]:
        """Cited hits first, then the search hits of other units, cut to k."""
        keys = {(self.act_of(h.chunk.doc_id), h.chunk.unit_id) for h in cited}
        rest = [h for h in hits if (self.act_of(h.chunk.doc_id), h.chunk.unit_id) not in keys]
        return [*cited, *rest][:k]


def chunk_order(chunk: Chunk) -> int:
    tail = chunk.chunk_id.rsplit("#", 1)
    return int(tail[1]) if len(tail) == 2 and tail[1].isdigit() else 0


def fetch_unit_chunks(client: QdrantClient, collection: str, doc_ids: Sequence[str],
           unit_id: str) -> list[Chunk]:  # fmt: skip
    flt = models.Filter(must=[
        models.FieldCondition(key="doc_id", match=models.MatchAny(any=list(doc_ids))),
        models.FieldCondition(key="unit_id", match=models.MatchValue(value=unit_id)),
    ])  # fmt: skip
    points, _ = client.scroll(collection, scroll_filter=flt, limit=256, with_payload=True,
                              with_vectors=False)  # fmt: skip
    chunks = []
    for p in points:
        payload = dict(p.payload or {})
        payload.pop("text", None)
        payload.pop("content_hash", None)
        chunks.append(Chunk.model_validate(payload))
    return sorted(chunks, key=lambda c: (c.doc_id, chunk_order(c)))
