"""Structure-preserving chunking of `LegalDocument`s.

Two-level output, for parent-child retrieval:

- **parent** chunk = one whole legal unit (article, provision, preamble part). It is what
  the LLM receives as context.
- **child** chunks = groups of consecutive top-level paragraphs ("apartados") of that unit,
  packed up to a token budget. They are what gets embedded and searched. Oversized
  apartados are split on paragraph boundaries, and as a last resort on sentences.

Every child text starts with a contextual header (document > hierarchy > unit heading),
so a paragraph like "2. Lo dispuesto en el apartado anterior..." is still retrievable.

Usage:
    uv run python -m mifid_compass.chunking.structural data/processed/ley-6-2023-es.json
"""

import argparse
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from datetime import date
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field

from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph, UnitKind

TokenCounter = Callable[[str], int]


def approx_tokens(text: str) -> int:
    """Cheap token estimate (~4 chars/token for EN/ES with XLM-R style tokenizers).

    Swap for a real tokenizer (e.g. bge-m3's) once the index module is in place.
    """
    return max(1, len(text) // 4)


class ChunkRole(StrEnum):
    PARENT = "parent"
    CHILD = "child"


class Chunk(BaseModel):
    chunk_id: str  # "<doc_id>:<unit_id>" for parents, "<doc_id>:<unit_id>#<n>" for children
    role: ChunkRole
    parent_id: str | None = None
    doc_id: str
    unit_id: str
    unit_kind: UnitKind
    layer: Layer
    language: str
    version_date: date | None = None
    regulation: str | None = None
    status: str = "in_force"
    citation: str  # human readable: "Art. 204.1-2"
    paragraph_refs: list[str] = Field(default_factory=list)  # top-level refs covered
    hierarchy: list[str] = Field(default_factory=list)  # "TÍTULO VIII Normas de conducta"
    header: str  # contextual header prepended to `text`
    body: str  # the legal text only
    tokens: int

    @property
    def text(self) -> str:
        """Text to embed / show: header + body."""
        return f"{self.header}\n\n{self.body}"


class ChunkingConfig(BaseModel):
    max_tokens: int = 400  # hard budget for a child's body
    min_tokens: int = 120  # keep packing apartados until at least this size
    include_quoted: bool = True  # text other acts quote inside amending provisions


# --- helpers ------------------------------------------------------------------------------

_UNIT_LABEL = {
    UnitKind.ARTICLE: "Art.",
    UnitKind.ADDITIONAL_PROVISION: "DA",
    UnitKind.TRANSITIONAL_PROVISION: "DT",
    UnitKind.REPEALING_PROVISION: "DD",
    UnitKind.FINAL_PROVISION: "DF",
    UnitKind.PREAMBLE: "Preámbulo",
    UnitKind.RECITAL: "Considerando",
    UnitKind.ANNEX: "Anexo",
}
_UNIT_LABEL_EN = {UnitKind.RECITAL: "Recital", UnitKind.ANNEX: "Annex"}
_SENTENCE_RE = re.compile(r"(?<=[.;:])\s+(?=[«A-ZÁÉÍÓÚÑ0-9])")


def _top_ref(p: Paragraph) -> str | None:
    return p.ref.split(".")[0] if p.ref else None


def _unit_label(unit: LegalUnit, lang: str = "es") -> str:
    if unit.kind is UnitKind.QA:
        # heading is "Q&A 2.5. <question>" (ESMA) or "P&R 3.4. <pregunta>" (CNMV)
        prefix = unit.heading.split(" ", 1)[0]
        return f"{prefix} {unit.number}"
    if unit.kind is UnitKind.GUIDELINE:
        return unit.title or unit.heading
    if lang == "en" and unit.kind in _UNIT_LABEL_EN:
        label = _UNIT_LABEL_EN[unit.kind]
    else:
        label = _UNIT_LABEL.get(unit.kind, unit.kind.value)
    if unit.kind is UnitKind.ARTICLE:
        return f"{label} {unit.number}"
    if unit.kind in {UnitKind.RECITAL, UnitKind.ANNEX} and unit.number:
        return f"{label} {unit.number}"
    if unit.number:
        n = unit.unit_id.split("-", 1)[-1]  # BOE provisions: "primera" -> "da-1" -> "1"
        return f"{label} {n}"
    return label


def _citation(unit: LegalUnit, refs: Sequence[str], lang: str = "es") -> str:
    if unit.kind is UnitKind.GUIDELINE and refs:
        # ESMA cites guidelines by paragraph number: "paragraph 19 of the guidelines"
        return f"¶{refs[0]}" if len(refs) == 1 else f"¶{refs[0]}-{refs[-1]}"
    base = _unit_label(unit, lang)
    if not refs or unit.kind is UnitKind.QA:
        return base
    if len(refs) == 1:
        return f"{base}.{refs[0]}"
    return f"{base}.{refs[0]}-{refs[-1]}"


def _hierarchy_labels(unit: LegalUnit) -> list[str]:
    return [f"{h.label} {h.title}".strip() if h.title else h.label for h in unit.hierarchy]


def _header(doc: LegalDocument, unit: LegalUnit) -> str:
    return " > ".join([doc.title, *_hierarchy_labels(unit), unit.heading])


def _group_by_apartado(paragraphs: Iterable[Paragraph]) -> list[list[Paragraph]]:
    """Consecutive paragraphs sharing the same top-level ref form one group."""
    groups: list[list[Paragraph]] = []
    current_key: object = object()
    for p in paragraphs:
        key = _top_ref(p)
        if not groups or key != current_key:
            groups.append([])
            current_key = key
        groups[-1].append(p)
    return groups


def _greedy_join(units: list[str], max_tokens: int, count: TokenCounter) -> list[str]:
    parts: list[str] = []
    buf = ""
    for u in units:
        candidate = f"{buf} {u}".strip()
        if buf and count(candidate) > max_tokens:
            parts.append(buf)
            buf = u
        else:
            buf = candidate
    if buf:
        parts.append(buf)
    return parts


def _split_long_text(text: str, max_tokens: int, count: TokenCounter) -> list[str]:
    """Split an oversized paragraph on sentences; split run-on sentences on words."""
    parts: list[str] = []
    for piece in _greedy_join(_SENTENCE_RE.split(text), max_tokens, count):
        if count(piece) > max_tokens:
            parts.extend(_greedy_join(piece.split(), max_tokens, count))
        else:
            parts.append(piece)
    return parts


def _pack(
    groups: list[list[Paragraph]], cfg: ChunkingConfig, count: TokenCounter
) -> list[tuple[list[str], list[str | None]]]:
    """Pack apartado groups into pieces of (texts, top_refs) within the token budget."""
    # 1) break oversized groups into paragraph-level (and sentence-level) items
    items: list[tuple[str, str | None, bool]] = []  # (text, top_ref, starts_group)
    for group in groups:
        group_texts = [p.text for p in group]
        ref = _top_ref(group[0])
        if count("\n".join(group_texts)) <= cfg.max_tokens:
            items.append(("\n".join(group_texts), ref, True))
            continue
        first = True
        for t in group_texts:
            for piece in _split_long_text(t, cfg.max_tokens, count):
                items.append((piece, ref, first))
                first = False

    # 2) greedy packing: close a piece when adding the next item would exceed max_tokens,
    #    or when the piece is already >= min_tokens and the next item opens a new apartado.
    pieces: list[tuple[list[str], list[str | None]]] = []
    texts: list[str] = []
    refs: list[str | None] = []
    for text, ref, starts_group in items:
        if texts:
            size = count("\n".join(texts))
            too_big = count("\n".join([*texts, text])) > cfg.max_tokens
            if too_big or (starts_group and size >= cfg.min_tokens):
                pieces.append((texts, refs))
                texts, refs = [], []
        texts.append(text)
        refs.append(ref)
    if texts:
        pieces.append((texts, refs))

    # 3) fold undersized pieces into their predecessor when the result still fits
    merged: list[tuple[list[str], list[str | None]]] = []
    for piece_texts, piece_refs in pieces:
        if merged and count("\n".join(piece_texts)) < cfg.min_tokens:
            prev_texts, prev_refs = merged[-1]
            if count("\n".join([*prev_texts, *piece_texts])) <= cfg.max_tokens:
                merged[-1] = ([*prev_texts, *piece_texts], [*prev_refs, *piece_refs])
                continue
        merged.append((piece_texts, piece_refs))
    return merged


def _dedupe(refs: Iterable[str | None]) -> list[str]:
    out: list[str] = []
    for r in refs:
        if r and r not in out:
            out.append(r)
    return out


# --- public API ---------------------------------------------------------------------------


def chunk_unit(
    doc: LegalDocument,
    unit: LegalUnit,
    cfg: ChunkingConfig | None = None,
    count: TokenCounter = approx_tokens,
) -> list[Chunk]:
    cfg = cfg or ChunkingConfig()
    paragraphs = [p for p in unit.paragraphs if cfg.include_quoted or not p.quoted]
    if not paragraphs:
        return []

    header = _header(doc, unit)
    common = {
        "doc_id": doc.doc_id,
        "unit_id": unit.unit_id,
        "unit_kind": unit.kind,
        "layer": doc.layer,
        "language": doc.language,
        "version_date": doc.version_date,
        "regulation": doc.regulation,
        "status": doc.status,
        "hierarchy": _hierarchy_labels(unit),
        "header": header,
    }
    parent_id = f"{doc.doc_id}:{unit.unit_id}"
    parent_body = "\n".join(p.text for p in paragraphs)
    all_refs = _dedupe(_top_ref(p) for p in paragraphs)
    parent = Chunk(
        chunk_id=parent_id,
        role=ChunkRole.PARENT,
        citation=_unit_label(unit, doc.language),
        paragraph_refs=all_refs,
        body=parent_body,
        tokens=count(parent_body),
        **common,  # type: ignore[arg-type]
    )

    children = []
    for i, (texts, refs) in enumerate(_pack(_group_by_apartado(paragraphs), cfg, count)):
        body = "\n".join(texts)
        covered = _dedupe(refs)
        children.append(
            Chunk(
                chunk_id=f"{parent_id}#{i}",
                role=ChunkRole.CHILD,
                parent_id=parent_id,
                citation=_citation(unit, covered, doc.language),
                paragraph_refs=covered,
                body=body,
                tokens=count(body),
                **common,  # type: ignore[arg-type]
            )
        )
    return [parent, *children]


def chunk_document(
    doc: LegalDocument,
    cfg: ChunkingConfig | None = None,
    count: TokenCounter = approx_tokens,
) -> list[Chunk]:
    return [c for unit in doc.units for c in chunk_unit(doc, unit, cfg, count)]


def fixed_size_chunks(
    doc: LegalDocument,
    size: int = 400,
    overlap: int = 50,
    count: TokenCounter = approx_tokens,
) -> list[Chunk]:
    """Baseline for ablations: structure-blind windows over the whole document text.

    Word-based windows sized with `count`; metadata points to the unit where each
    window starts, so citation accuracy can still be measured for the baseline.
    """
    if overlap >= size:
        raise ValueError("overlap must be smaller than size")
    words: list[tuple[str, LegalUnit]] = []
    for unit in doc.units:
        for p in unit.paragraphs:
            words.extend((w, unit) for w in p.text.split())

    chunks: list[Chunk] = []
    start = 0
    while start < len(words):
        end = start
        while end < len(words) and count(" ".join(w for w, _ in words[start : end + 1])) <= size:
            end += 1
        end = max(end, start + 1)
        body = " ".join(w for w, _ in words[start:end])
        unit = words[start][1]
        chunks.append(
            Chunk(
                chunk_id=f"{doc.doc_id}:fixed#{len(chunks)}",
                role=ChunkRole.CHILD,
                doc_id=doc.doc_id,
                unit_id=unit.unit_id,
                unit_kind=unit.kind,
                layer=doc.layer,
                language=doc.language,
                version_date=doc.version_date,
                regulation=doc.regulation,
                status=doc.status,
                citation=_unit_label(unit, doc.language),
                header=doc.title,
                body=body,
                tokens=count(body),
            )
        )
        if end >= len(words):
            break
        # step back by `overlap` tokens worth of words
        back = end
        while back > start + 1 and count(" ".join(w for w, _ in words[back - 1 : end])) <= overlap:
            back -= 1
        start = back if back > start else end
    return chunks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chunk a parsed LegalDocument (JSON).")
    parser.add_argument("document", type=Path)
    parser.add_argument("--out", type=Path, default=Path("data/chunks"))
    parser.add_argument("--max-tokens", type=int, default=ChunkingConfig().max_tokens)
    parser.add_argument("--min-tokens", type=int, default=ChunkingConfig().min_tokens)
    parser.add_argument("--fixed", action="store_true", help="baseline fixed-size windows")
    args = parser.parse_args(argv)

    doc = LegalDocument.model_validate_json(args.document.read_text(encoding="utf-8"))
    if args.fixed:
        chunks = fixed_size_chunks(doc, size=args.max_tokens)
        suffix = "fixed"
    else:
        cfg = ChunkingConfig(max_tokens=args.max_tokens, min_tokens=args.min_tokens)
        chunks = chunk_document(doc, cfg)
        suffix = "structural"

    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / f"{doc.doc_id}.{suffix}.jsonl"
    with target.open("w", encoding="utf-8") as f:
        for c in chunks:
            f.write(c.model_dump_json() + "\n")

    children = [c for c in chunks if c.role is ChunkRole.CHILD]
    sizes = sorted(c.tokens for c in children)
    print(
        f"{target}: {len(chunks) - len(children)} parents, {len(children)} children | "
        f"child tokens p50={sizes[len(sizes) // 2]} p95={sizes[int(len(sizes) * 0.95)]} "
        f"max={sizes[-1]}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
