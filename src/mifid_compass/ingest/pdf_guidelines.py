"""Parser for ESMA guidelines PDFs (e.g. ESMA35-43-3172 suitability, ESMA35-43-3448).

Structure exploited:

- section headings in bold: roman ("I. Scope", "I.II KNOW YOUR CLIENT ...") or arabic
  ("1. Scope", "5.2 ...") numbering, then unnumbered bold topic headings;
- body paragraphs numbered continuously across the document ("19.", "20.") - ESMA
  cites them as "paragraph 19 of the guidelines", so they become paragraph refs;
- points "a)", "(i)" and bullets inside a paragraph inherit its ref;
- italic markers "General guideline N" / "Supporting guidelines";
- "Relevant legislation: ..." lines (bold) are kept as text: they feed cross-references.

One `LegalUnit` (kind ``guideline``) per lowest-level heading.

Usage:
    uv run python -m mifid_compass.ingest.pdf_guidelines data/raw/esma-suitability-guidelines.pdf \
        --doc-id esma-suitability-guidelines --title "ESMA Guidelines on ... suitability"
"""

import argparse
import re
import sys
from pathlib import Path

from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.pdf_layout import (
    Block,
    Line,
    ends_clause,
    extract_lines,
    group_paragraphs,
)
from mifid_compass.ingest.schema import (
    HierarchyLevel,
    HierarchyNode,
    LegalDocument,
    LegalUnit,
    Paragraph,
    UnitKind,
)

_PARA_RE = re.compile(r"^(\d{1,3})\.(?:\s+|$)")
_POINT_RE = re.compile(r"^(\(?[a-z]{1,2}\)|\(?[ivx]+\)|[a-z]\.)\s")
_BULLET_RE = re.compile(r"^[•▪◦\-\u2013]\s")
_TOP_RE = re.compile(r"^(?:[IVX]+|\d{1,2})\.\s+\S")  # "I. Scope", "5. Guidelines ..."
_SUB_RE = re.compile(r"^(?:[IVX]+\.[IVX]+|\d{1,2}\.\d{1,2})\.?\s+\S")  # "I.II", "2.3"
_GUIDELINE_RE = re.compile(r"^General guideline\s+(\d+)", re.IGNORECASE)
_SUPPORTING_RE = re.compile(r"^Supporting guidelines?$", re.IGNORECASE)
_RELEVANT_RE = re.compile(r"^Relevant legislation", re.IGNORECASE)


def _left_margin(lines: list[Line]) -> float:
    xs = sorted(round(ln.x0) for ln in lines if _PARA_RE.match(ln.text))
    return xs[len(xs) // 2] if xs else min(ln.x0 for ln in lines)


def _is_heading(block: Block, body_size: float) -> bool:
    text = block.text
    if _RELEVANT_RE.match(text) or (_PARA_RE.match(text) and not block.bold):
        return False
    return (block.bold or block.size >= body_size + 2) and len(text) < 250


def _heading_level(text: str) -> HierarchyLevel:
    if _SUB_RE.match(text):
        return HierarchyLevel.CHAPTER
    if _TOP_RE.match(text):
        return HierarchyLevel.TITLE
    return HierarchyLevel.SECTION


def parse_guidelines_pdf(
    source: Path | bytes,
    doc_id: str,
    title: str,
    source_url: str | None = None,
    language: str = "en",
) -> LegalDocument:
    lines = extract_lines(source)
    if not lines:
        raise ValueError("No text found in PDF")
    margin = _left_margin(lines)
    body_size = max(set(ln.size for ln in lines), key=[ln.size for ln in lines].count)

    def starts(ln: Line, prev: Line) -> bool:
        if abs(ln.x0 - margin) <= 4 and _PARA_RE.match(ln.text):
            return True
        if _BULLET_RE.match(ln.text):
            return True
        # "(b) of the UCITS Directive" can be a wrapped line: only a point if the previous
        # line closes a clause or the point is outdented relative to it.
        return bool(_POINT_RE.match(ln.text)) and (ends_clause(prev.text) or ln.x0 < prev.x0 - 2)

    blocks = group_paragraphs(lines, starts)

    units: list[LegalUnit] = []
    hierarchy: list[HierarchyNode] = []
    pending_heading: str | None = None
    pending_guideline: str | None = None
    current: LegalUnit | None = None
    para_ref: str | None = None
    started = False

    def close() -> None:
        nonlocal current
        if current is not None and current.paragraphs:
            units.append(current)
        current = None

    for block in blocks:
        text = block.text
        if _is_heading(block, body_size):
            level = _heading_level(text)
            if not started:
                if level is not HierarchyLevel.TITLE:
                    continue  # cover page, "Guidelines" banner...
                started = True
            close()
            if level is HierarchyLevel.SECTION:
                pending_heading = text
                continue
            order = [HierarchyLevel.TITLE, HierarchyLevel.CHAPTER]
            while hierarchy and order.index(hierarchy[-1].level) >= order.index(level):
                hierarchy.pop()
            node_label, _, rest = text.partition(" ")
            hierarchy.append(HierarchyNode(level=level, label=node_label, title=rest or None))
            pending_heading = None
            continue
        if not started:
            continue
        if block.italic and (m := _GUIDELINE_RE.match(text)):
            pending_guideline = m.group(1)
            continue
        if block.italic and _SUPPORTING_RE.match(text):
            continue

        if current is None:
            if pending_heading:
                heading, path = pending_heading, list(hierarchy)
            elif hierarchy:
                last = hierarchy[-1]
                heading = f"{last.label} {last.title or ''}".strip()
                path = hierarchy[:-1]
            else:
                heading, path = title, []
            current = LegalUnit(
                unit_id=f"s-{len(units) + 1:03d}",
                kind=UnitKind.GUIDELINE,
                heading=heading,
                title=heading,
                hierarchy=[h.model_copy() for h in path],
                anchor=f"p{block.first.page}",
            )
            pending_heading = None
            para_ref = None
        if pending_guideline and current.number is None:
            current.number = pending_guideline
            pending_guideline = None

        label: str | None = None
        if m := _PARA_RE.match(text):
            if abs(block.first.x0 - margin) <= 4:
                label = para_ref = m.group(1)
        elif m := _POINT_RE.match(text):
            label = m.group(1).strip("().")
        current.paragraphs.append(
            Paragraph(
                text=text,
                label=label,
                ref=para_ref
                if label is None or label == para_ref or para_ref is None
                else f"{para_ref}.{label}",
            )
        )
    close()

    return LegalDocument(
        doc_id=doc_id,
        title=title,
        layer=Layer.LEVEL_3_GUIDELINES,
        language=language,
        source_url=source_url,
        units=units,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Parse an ESMA guidelines PDF to JSON.")
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--doc-id", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--out", type=Path, default=Path("data/processed"))
    args = parser.parse_args(argv)
    doc = parse_guidelines_pdf(args.pdf, args.doc_id, args.title)
    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / f"{doc.doc_id}.json"
    target.write_text(doc.model_dump_json(indent=2), encoding="utf-8")
    print(f"{target}: {len(doc.units)} units")
    return 0


if __name__ == "__main__":
    sys.exit(main())
