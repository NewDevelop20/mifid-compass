"""Retrieved hits -> numbered sources for the prompt.

Hits are grouped by unit (doc_id, unit_id) in rank order; each unit is one source
``[S<n>]``. Its citation is the canonical one from chunking: the children's citations
("Art. 25.2; Art. 25.6") in ``children`` mode, the parent's ("Art. 25") in ``parents``
mode. The text is bounded by `ContextConfig.max_tokens` (approximate tokens): sources are
added in rank order until the budget is spent; the first one is always kept (cut if needed).

With `complete_paragraphs` (children mode), the budget left over then completes the numbered
paragraphs ("apartados") of which the search only found one piece (`retrieval.siblings`), so
the model does not read conditions (b) to (d) of a list without (a). It runs after the sources
are chosen: it never removes or reorders one.
"""

from collections.abc import Mapping, Sequence
from itertools import pairwise

from pydantic import BaseModel, Field

from mifid_compass.chunking.structural import Chunk, ChunkRole, approx_tokens
from mifid_compass.generation.config import ContextConfig, ContextMode
from mifid_compass.index.docstore import child_position
from mifid_compass.retrieval.hybrid import Hit


class Source(BaseModel):
    id: str  # "S1"
    doc_id: str
    unit_id: str
    citation: str
    title: str
    layer: str
    language: str
    text: str
    chunk_ids: list[str] = Field(default_factory=list)  # children shown, in the order of `text`


def _dedupe(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if i))


def _title(chunk: Chunk, titles: Mapping[str, str]) -> str:
    return titles.get(chunk.doc_id) or chunk.regulation or chunk.doc_id


def _unit_source(hits: Sequence[Hit], mode: ContextMode, titles: Mapping[str, str]) -> Source:
    first = hits[0].chunk
    parent = next((h.parent for h in hits if h.parent is not None), None)
    if first.role is ChunkRole.PARENT:
        parent = first
    if mode is ContextMode.PARENTS and parent is not None:
        citation, text, ids = parent.citation, parent.body, [parent.chunk_id]
    else:
        children = [h.chunk for h in hits]
        citation = "; ".join(_dedupe([c.citation for c in children]))
        text = "\n[...]\n".join(_dedupe([c.body.strip() for c in children]))
        ids = _dedupe([c.chunk_id for c in children])
    return Source(id="", doc_id=first.doc_id, unit_id=first.unit_id, citation=citation,
                  title=_title(first, titles), layer=first.layer, language=first.language,
                  text=text, chunk_ids=ids)  # fmt: skip


def _cut(text: str, max_tokens: int) -> str:
    max_chars = max_tokens * 4  # approx_tokens counts ~4 chars per token
    return text if len(text) <= max_chars else text[:max_chars].rstrip() + " [...]"


def _missing_pieces(hits: Sequence[Hit], max_paragraph_tokens: int) -> list[list[Chunk]]:
    """For each incomplete apartado of a unit, best hit first, the children not retrieved.

    An apartado longer than `max_paragraph_tokens` is left as it is (the definitions of
    Article 4(1) of MiFID II are one apartado of several thousand tokens).
    """
    shown = {h.chunk.chunk_id for h in hits}
    out: list[list[Chunk]] = []
    seen: set[str] = set()
    for h in hits:
        for ref in h.chunk.paragraph_refs:
            if ref in seen:
                continue
            seen.add(ref)
            pieces = [h.chunk, *(c for c in h.siblings if ref in c.paragraph_refs)]
            missing = [c for c in pieces if c.chunk_id not in shown]
            size = sum(approx_tokens(c.body) for c in pieces)
            if missing and size <= max_paragraph_tokens:
                out.append(missing)
    return out


def _in_document_order(src: Source, chunks: Sequence[Chunk]) -> Source:
    """`src` rebuilt from `chunks`: consecutive ones joined, a gap marked with [...]."""
    ordered = sorted(chunks, key=child_position)
    text = ordered[0].body.strip()
    for previous, chunk in pairwise(ordered):
        adjacent = child_position(chunk) == child_position(previous) + 1
        text += ("\n" if adjacent else "\n[...]\n") + chunk.body.strip()
    return src.model_copy(update={
        "citation": "; ".join(_dedupe([c.citation for c in ordered])), "text": text,
        "chunk_ids": [c.chunk_id for c in ordered],
    })  # fmt: skip


def _complete(
    sources: Sequence[Source], units: Sequence[Sequence[Hit]], budget: int, cfg: ContextConfig
) -> list[Source]:
    """Spend `budget` on the missing pieces of the apartados shown, best source first."""
    out: list[Source] = []
    for src, hits in zip(sources, units, strict=True):
        chunks = {h.chunk.chunk_id: h.chunk for h in hits}
        retrieved = len(chunks)
        for missing in _missing_pieces(hits, cfg.max_paragraph_tokens):
            new = [c for c in missing if c.chunk_id not in chunks]
            cost = sum(approx_tokens(c.body) for c in new)
            if cost <= budget:
                budget -= cost
                chunks.update({c.chunk_id: c for c in new})
        out.append(_in_document_order(src, list(chunks.values()))
                   if len(chunks) > retrieved else src)  # fmt: skip
    return out


def build_sources(
    hits: Sequence[Hit], cfg: ContextConfig, titles: Mapping[str, str] | None = None
) -> list[Source]:
    units: dict[tuple[str, str], list[Hit]] = {}
    for h in hits:
        units.setdefault((h.chunk.doc_id, h.chunk.unit_id), []).append(h)
    sources: list[Source] = []
    used: list[list[Hit]] = []
    budget = cfg.max_tokens
    for unit_hits in units.values():
        if len(sources) == cfg.max_sources:
            break
        src = _unit_source(unit_hits, cfg.mode, titles or {})
        cost = approx_tokens(src.text)
        if cost > budget:
            if sources:
                continue  # a later, shorter unit may still fit
            src.text, cost = _cut(src.text, budget), budget
        budget -= cost
        src.id = f"S{len(sources) + 1}"
        sources.append(src)
        used.append(unit_hits)
    if cfg.complete_paragraphs and cfg.mode is ContextMode.CHILDREN and budget > 0:
        return _complete(sources, used, budget, cfg)
    return sources


def render_sources(sources: Sequence[Source]) -> str:
    blocks = [
        f"[{s.id}] {s.title} · {s.citation} (layer: {s.layer}, language: {s.language})\n{s.text}"
        for s in sources
    ]
    return "\n\n".join(blocks)
