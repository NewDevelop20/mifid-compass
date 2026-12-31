"""Parser for EUR-Lex acts exported to Markdown (files in `sources/`, one per OJ act).

Expected layout (EUR-Lex "L_<OJ>.<page>" export, EN or ES):

- blocks separated by ``---``: OJ header table | enacting body | footnotes | annexes;
- body: citations, ``Whereas:`` / ``Considerando lo siguiente:``, recitals ``(1) ...``,
  ``HAVE ADOPTED THIS DIRECTIVE:``, then the enacting terms;
- hierarchy: ``## TITLE II`` / ``## *CHAPTER I*`` / ``## Section 2``, each followed by its
  title (``## **...**``);
- articles: ``### Article 25`` followed by the title as ``### Title`` or ``**Title**``;
- paragraphs ``1.``, points ``(a)``, ``(i)``, ``(1)`` (definitions), unnumbered
  subparagraphs; annexes start with ``# ANNEX I``.

Amending acts quote other acts' provisions (headings starting with ‘ or «, or an
article number that goes backwards): those are kept as quoted paragraphs of the
amending article instead of becoming units.

Usage:
    uv run python -m mifid_compass.ingest.md_eurlex sources/original/L_2014173EN.01034901.md \
        --doc-id mifid2-en --title "Directive 2014/65/EU (MiFID II)"
"""

import argparse
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import (
    HierarchyLevel,
    HierarchyNode,
    LegalDocument,
    LegalUnit,
    Link,
    Paragraph,
    UnitKind,
)

_LATIN_SUFFIXES = ["bis", "ter", "quater", "quinquies", "sexies", "septies", "octies",
                   "nonies", "decies"]  # fmt: skip
# "### Article 25" (OJ) / "#### Article 16a" (consolidated) / "#### Artículo 16 bis"
_ARTICLE_RE = re.compile(
    r"^#{3,4}\s+(?:Article|Artículo)\s+(\d+)\s*([a-z]{1,2}|" + "|".join(_LATIN_SUFFIXES) + r")?\s*$"
)
_HIER_RE = re.compile(
    r"^##\s+\*{0,3}(TITLE|TÍTULO|CHAPTER|CAPÍTULO|Section|Sección|Sub-section|Subsección)"
    r"\s+([0-9IVXLC]+[A-Z]?(?:\s+bis)?)\*{0,3}\s*$",
    re.IGNORECASE,
)
_HEADING_TITLE_RE = re.compile(r"^#{2,3}\s+(.+?)\s*$")
_BOLD_LINE_RE = re.compile(r"^\*{1,3}([^*].*?)\*{1,3}$")
_ANNEX_RE = re.compile(r"^#{1,2}\s+(ANNEX|ANEXO)\s*([IVXLC]*)\s*$")
_RECITALS_START_RE = re.compile(r"^(Whereas|Considerando lo siguiente)\s*:", re.IGNORECASE)
_ENACTING_RE = re.compile(r"^(HAVE|HAS|HAN|HA) (ADOPTED|ADOPTADO)\b", re.IGNORECASE)
_RECITAL_RE = re.compile(r"^\((\d+)\)\s+(.*)$")
_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")
_QUOTE_START = ("‘", "'", "«", "“", '"')
_CORRELATION_RE = re.compile(r"correlation table|tabla de correspondencias", re.IGNORECASE)
_OJ_DATE_RE = re.compile(r"^\|\s*(\d{1,2})\.(\d{1,2})\.(\d{4})\s*\|")

# --- consolidated texts (CELEX 0yyyyXnnnn-yyyymmdd) ------------------------------------------
# header line "02014L0065 — EN — 06.06.2026 — 014.001"
_CONSOLIDATED_RE = re.compile(
    r"^(0\d{4}[A-Z]\d{4})\s+—\s+[A-Z]{2}\s+—\s+(\d{2})\.(\d{2})\.(\d{4})", re.MULTILINE
)
_MARKER = r"[►▼◄][A-Z]?\d*"
# a line holding only amendment markers: "▼B", "►C1", "◄", "[▼M8](https://...)"
_MARKER_LINE_RE = re.compile(
    rf"^\s*(?:\[{_MARKER}\]\([^)]*\)|{_MARKER})(?:\s+(?:\[{_MARKER}\]\([^)]*\)|{_MARKER}))*\s*$"
)
_INLINE_MARKER_RE = re.compile(rf"\[{_MARKER}\]\([^)]*\)|[►▼][A-Z]\d*|◄")
# footnote calls "( 7 )" (EUR-Lex puts spaces inside; real points "(7)" have none)
_FOOTNOTE_CALL_RE = re.compile(r"\s?\(\s\d{1,3}\s\)")
# footnote text at the end of the act: "( 15 ) Directive 2014/17/EU ..."
_FOOTNOTE_LINE_RE = re.compile(rf"^\s*(?:\[{_MARKER}\]\([^)]*\)\s*)?\(\s\d{{1,3}}\s\)\s")
# a paragraph / point label alone on its line, followed by its text on the next one
_LONE_LABEL_RE = re.compile(
    r"^(\d{1,3}[a-z]?\.|\(\d{1,3}[a-z]?\)|\([a-z]{1,2}\)|\([ivxlc]+[a-z]?\)|[a-z]{1,2}\)|[ivxlc]+[a-z]?\)|[—–•-])$"
)
# a deleted provision: the marker followed by a run of dashes, "[▼M12](https://...) —————"
_DELETION_LINE_RE = re.compile(r"^(?:[—–]{2,}|_{3,})[—–_\s]*$")  # not the "---" separators
DELETED_TOKEN = "[deleted]"
# Spanish inserted labels at the start of a line, "62 bis)" / "3 ter." -> "62a)" / "3b."
_LATIN_LABEL_RE = re.compile(
    r"^(\(?)(\d{1,3}|[a-z]{1,6}) (" + "|".join(_LATIN_SUFFIXES) + r")([.)])"
)
_DELETED_RE = re.compile(
    r"^(?:\d{1,3}[a-z]?\.|\(?[0-9a-z]{1,4}\))?\s*\(?(deleted|repealed|suprimid[oa]|derogad[oa])\)?\.?$",
    re.IGNORECASE,
)


def _article_number(digits: str, suffix: str | None) -> str:
    """'16' + 'a' -> '16a'; '16' + 'bis' -> '16a' (so EN and ES versions share unit ids)."""
    if not suffix:
        return digits
    if suffix in _LATIN_SUFFIXES:
        return digits + chr(ord("a") + _LATIN_SUFFIXES.index(suffix))
    return digits + suffix


def consolidated_header(md: str) -> tuple[str, date] | None:
    """(consolidated CELEX, consolidation date) if `md` is an EUR-Lex consolidated text."""
    m = _CONSOLIDATED_RE.search("\n".join(md.splitlines()[:12]))
    if not m:
        return None
    return m.group(1), date(int(m.group(4)), int(m.group(3)), int(m.group(2)))


def strip_consolidation(md: str) -> str:
    """Remove amendment markers and footnotes; join lone paragraph labels to their text."""
    out: list[str] = []
    pending: str | None = None
    for raw in md.splitlines():
        line = raw.strip()
        if _MARKER_LINE_RE.match(line) or _FOOTNOTE_LINE_RE.match(line):
            continue
        line = _FOOTNOTE_CALL_RE.sub("", _INLINE_MARKER_RE.sub("", line))
        line = re.sub(r"\s+([,.;:)])", r"\1", re.sub(r"\s{2,}", " ", line)).strip()
        if _DELETION_LINE_RE.match(line):
            line = DELETED_TOKEN
        line = _LATIN_LABEL_RE.sub(
            lambda m: m.group(1) + _article_number(m.group(2), m.group(3)) + m.group(4), line
        )
        if not line:
            if pending is None:
                out.append("")
            continue
        if pending is not None:
            if line.startswith(("#", "|", "---")) or _LONE_LABEL_RE.match(line):
                # a lone label without text ("1." before "(a)"): keep it on its own line
                out.append(pending)
            else:
                line = f"{pending} {line}"
            pending = None
        if _LONE_LABEL_RE.match(line):
            pending = line
            continue
        out.append(line)
    if pending is not None:
        out.append(pending)
    return "\n".join(out)


_LEVEL = {
    "title": HierarchyLevel.TITLE, "título": HierarchyLevel.TITLE,
    "chapter": HierarchyLevel.CHAPTER, "capítulo": HierarchyLevel.CHAPTER,
    "section": HierarchyLevel.SECTION, "sección": HierarchyLevel.SECTION,
    "sub-section": HierarchyLevel.SUBSECTION, "subsección": HierarchyLevel.SUBSECTION,
}  # fmt: skip
_ORDER = [HierarchyLevel.TITLE, HierarchyLevel.CHAPTER, HierarchyLevel.SECTION,
          HierarchyLevel.SUBSECTION]  # fmt: skip

# --- paragraph numbering ------------------------------------------------------------------
# EU acts nest "1." > "(a)" > "(i)", with "(1)" lists inside definitions. The kind of a
# label decides its depth relative to the labels already open (a small outline stack).
_NUM_RE = re.compile(r"^(\d{1,3}[a-z]?)\.\s+")
# "(a)" in English texts, "a)" in Spanish ones
_PAREN_RE = re.compile(r"^\(?(\d{1,3}[a-z]?|[a-z]{1,2}|[ivxlc]+[a-z]?)\)\s+")
_ROMAN = re.compile(r"^[ivxlc]+$")


def _label_kind(label: str, stack: list[tuple[str, str]], dotted: bool) -> str:
    if dotted:
        return "num"
    if label[0].isdigit():
        return "pnum"
    if _ROMAN.match(label):
        # (i), (v), (x) are letters if they continue an open letter list: (h) -> (i)
        letters = [lab for kind, lab in stack if kind == "alpha"]
        if letters and len(label) == 1 and ord(label) == ord(letters[-1][-1]) + 1:
            return "alpha"
        return "roman"
    # an inserted roman point, "(viia)" after "(vii)", "(xvib)" after "(xvia)"
    romans = [lab for kind, lab in stack if kind == "roman"]
    if romans and label[:-1] in (romans[-1], romans[-1][:-1]):
        return "roman"
    return "alpha"


@dataclass
class _Outline:
    stack: list[tuple[str, str]] = field(default_factory=list)  # (kind, label)

    def push(self, text: str) -> tuple[str | None, str | None]:
        """Return (label, ref) for a paragraph, updating the open outline."""
        dotted = bool(m := _NUM_RE.match(text))
        if not m:
            m = _PAREN_RE.match(text)
        if not m:
            return None, self.ref
        label = m.group(1)
        kind = _label_kind(label, self.stack, dotted)
        kinds = [k for k, _ in self.stack]
        if kind in kinds:
            del self.stack[kinds.index(kind) :]
        self.stack.append((kind, label))
        return label, self.ref

    @property
    def ref(self) -> str | None:
        return ".".join(lab for _, lab in self.stack) or None


def _clean(text: str) -> tuple[str, list[Link]]:
    links = [Link(text=t, href=h) for t, h in _LINK_RE.findall(text)]
    text = _LINK_RE.sub(r"\1", text)
    text = re.sub(r"\*\*?([^*]+)\*\*?", r"\1", text)  # bold / italic markers
    return re.sub(r"\s+", " ", text).strip(), links


def _table_row(line: str) -> str | None:
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    if all(re.fullmatch(r":?-{3,}:?", c) for c in cells if c):
        return None  # separator row
    return " | ".join(c for c in cells if c)


def _blocks(md: str) -> list[list[str]]:
    blocks: list[list[str]] = [[]]
    for line in md.splitlines():
        if line.strip() == "---":
            blocks.append([])
        else:
            blocks[-1].append(line)
    return [b for b in blocks if any(ln.strip() for ln in b)]


def _oj_date(block: list[str]) -> date | None:
    for line in block:
        if m := _OJ_DATE_RE.match(line.strip()):
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    return None


def _strip_heading(line: str) -> str:
    m = _HEADING_TITLE_RE.match(line)
    text = m.group(1) if m else line
    b = _BOLD_LINE_RE.match(text.strip())
    return (b.group(1) if b else text).strip()


def parse_eurlex_md(
    md: str,
    doc_id: str,
    title: str,
    layer: Layer,
    language: str,
    source_url: str | None = None,
    recitals_md: str | None = None,
) -> LegalDocument:
    """Parse an OJ (original) or consolidated EUR-Lex Markdown export.

    Consolidated texts carry no recitals: pass the original act as `recitals_md` to take
    its recitals (they are not amended by consolidation).
    """
    if source_url is None and (m := re.search(r"<!--\s*Source:\s*(\S+)\s*-->", md)):
        source_url = m.group(1)
    header = consolidated_header(md)
    if header is not None:
        md = strip_consolidation(md)
    blocks = _blocks(md)
    if not blocks:
        raise ValueError("Empty document")
    version = header[1] if header else _oj_date(blocks[0])

    if header is not None:  # no enacting formula: the body is the block with the articles
        body_index = next(
            (i for i, b in enumerate(blocks) if any(_ARTICLE_RE.match(ln.strip()) for ln in b)),
            None,
        )
        if body_index is None:
            raise ValueError("No article found in the consolidated text")
    else:
        body_index = next(
            (i for i, b in enumerate(blocks) if any(_ENACTING_RE.match(ln.strip()) for ln in b)),
            None,
        )
        if body_index is None:
            raise ValueError("Enacting formula ('HAVE ADOPTED ...') not found")

    units: list[LegalUnit] = []
    if recitals_md is not None:
        original = parse_eurlex_md(recitals_md, doc_id, title, layer, language)
        units.extend(u for u in original.units if u.kind is UnitKind.RECITAL)
    units.extend(_parse_body(blocks[body_index], consolidated=header is not None))
    for block in blocks[body_index + 1 :]:
        first = next(ln.strip() for ln in block if ln.strip())
        if _ANNEX_RE.match(first):
            annex = _parse_annex(block)
            if annex is not None:
                units.append(annex)
        # other blocks are footnotes: dropped (they only hold OJ references)

    return LegalDocument(
        doc_id=doc_id, title=title, layer=layer, language=language,
        source_url=source_url, version_date=version, units=units,
    )  # fmt: skip


def _parse_body(lines: list[str], consolidated: bool = False) -> list[LegalUnit]:
    units: list[LegalUnit] = []
    hierarchy: list[HierarchyNode] = []
    # preamble -> recitals -> articles; a consolidated text starts with the articles
    state = "articles" if consolidated else "preamble"
    current: LegalUnit | None = None
    outline = _Outline()
    expect_title: str | None = None  # "hier" | "article"
    last_article = 0
    quoting = False

    def add_paragraph(text: str, quoted: bool) -> None:
        assert current is not None
        clean, links = _clean(text)
        if not clean:
            return
        if quoted:
            current.paragraphs.append(Paragraph(text=clean, quoted=True, ref=outline.ref,
                                                links=links))  # fmt: skip
            return
        label, ref = outline.push(clean)
        if consolidated and _LONE_LABEL_RE.match(clean):
            return  # a bare label ("1." before its points): it only moves the outline
        if consolidated and _DELETED_RE.match(clean):
            # "3. (deleted)" / "b) suprimida": keep the numbering, drop the empty provision
            current.amendment_notes.append(f"{ref or clean}: deleted")
            return
        current.paragraphs.append(Paragraph(text=clean, label=label, ref=ref, links=links))

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("<!--"):
            continue

        if state == "preamble":
            if _RECITALS_START_RE.match(line):
                state = "recitals"
            continue

        if state == "recitals":
            if _ENACTING_RE.match(line):
                state = "articles"
                continue
            if m := _RECITAL_RE.match(line):
                n = m.group(1)
                current = LegalUnit(unit_id=f"rec-{n}", kind=UnitKind.RECITAL, number=n,
                                    heading=f"({n})")  # fmt: skip
                units.append(current)
                outline = _Outline()
                text, links = _clean(m.group(2))
                current.paragraphs.append(Paragraph(text=text, links=links))
            elif current is not None:
                text, links = _clean(line)
                current.paragraphs.append(Paragraph(text=text, links=links))
            continue

        # --- enacting terms ---
        if consolidated and line == DELETED_TOKEN:
            if current is not None:
                current.amendment_notes.append(f"deleted after {outline.ref or 'the heading'}")
            continue
        if line.startswith(("*The President*", "*For the", "*Por el", "*El Presidente*")):
            break  # signatures
        m_art = _ARTICLE_RE.match(line)
        if m_art:
            number = _article_number(m_art.group(1), m_art.group(2))
            n = int(m_art.group(1))
            if current is not None and (quoting or n < last_article):
                add_paragraph(line.lstrip("#").strip(), quoted=True)  # quoted article heading
                continue
            last_article = n
            current = LegalUnit(
                unit_id=f"art-{number}", kind=UnitKind.ARTICLE, number=number,
                heading=line.lstrip("#").strip(),
                hierarchy=[h.model_copy() for h in hierarchy],
            )  # fmt: skip
            units.append(current)
            outline = _Outline()
            expect_title = "article"
            quoting = False
            continue

        if line.startswith("#") and line.lstrip("# ").startswith(_QUOTE_START):
            quoting = True  # amending provision quoting another act: "## ‘ *CHAPTER IIIA*"
        if quoting and current is not None:
            add_paragraph(line.lstrip("#").strip(), quoted=True)
            if line.rstrip("*").rstrip().endswith(("’.", "».", "”.", "';")):
                quoting = False
            continue

        if m_h := _HIER_RE.match(line):
            level = _LEVEL[m_h.group(1).lower()]
            while hierarchy and _ORDER.index(hierarchy[-1].level) >= _ORDER.index(level):
                hierarchy.pop()
            hierarchy.append(HierarchyNode(level=level, label=f"{m_h.group(1)} {m_h.group(2)}"))
            expect_title = "hier"
            continue

        if expect_title and (
            line.startswith("#")
            or _BOLD_LINE_RE.match(line)
            or (consolidated and expect_title == "article" and _plain_title(line))
        ):
            text = _strip_heading(line)
            if expect_title == "hier" and hierarchy:
                hierarchy[-1].title = text
            elif expect_title == "article" and current is not None:
                current.title = text
                current.heading = f"{current.heading}. {text}"
            expect_title = None
            continue
        expect_title = None

        if current is None or current.kind is not UnitKind.ARTICLE:
            continue
        if line.startswith("|"):
            row = _table_row(line)
            if row:
                add_paragraph(row, quoted=False)
            continue
        quoted = line.startswith(_QUOTE_START) and not _NUM_RE.match(line)
        add_paragraph(line, quoted=quoted)
        if quoted and not line.rstrip().endswith(("’.", "».", "”.", "’;")):
            quoting = True

    kept = [u for u in units if u.paragraphs]
    if consolidated:
        for u in kept:
            _note_paragraph_gaps(u)
    return kept


def _plain_title(line: str) -> bool:
    """Consolidated texts may print an article title as plain text ("Execution policy")."""
    return (
        len(line) <= 260
        and not line.endswith((".", ":", ";", ","))
        and not line.startswith(("(", "|", "‘", "«", "“"))
        and not _NUM_RE.match(line)
        and not _PAREN_RE.match(line)
    )


def _note_paragraph_gaps(unit: LegalUnit) -> None:
    """Consolidated exports drop deleted paragraphs: record the gaps in the numbering."""
    numbers = sorted({int(p.label) for p in unit.paragraphs if p.label and p.label.isdigit()
                      and p.ref == p.label})  # fmt: skip
    if not numbers:
        return
    noted = " ".join(unit.amendment_notes)
    for n in range(1, numbers[-1]):
        if n not in numbers and f"{n}: deleted" not in noted and f"after {n - 1}" not in noted:
            unit.amendment_notes.append(f"paragraph {n} not in the consolidated text (deleted)")


def _parse_annex(lines: list[str]) -> LegalUnit | None:
    content = [ln.strip() for ln in lines if ln.strip()]
    m = _ANNEX_RE.match(content[0])
    assert m is not None
    roman = m.group(2) or "I"
    title_line = next((ln for ln in content[1:] if not ln.startswith("|")), "")
    if _CORRELATION_RE.search(title_line):
        return None  # correlation tables map old/new article numbers: no normative content
    unit = LegalUnit(unit_id=f"annex-{roman.lower()}", kind=UnitKind.ANNEX, number=roman,
                     heading=f"{m.group(1).capitalize()} {roman}")  # fmt: skip
    for line in content[1:]:
        if line.startswith("|"):
            row = _table_row(line)
            if row:
                text, links = _clean(row)
                unit.paragraphs.append(Paragraph(text=text, links=links))
            continue
        text, links = _clean(line.lstrip("#").strip())
        if unit.title is None and (_BOLD_LINE_RE.match(line) or line.startswith("#")):
            unit.title = text
            unit.heading = f"{unit.heading}. {text}"
            continue
        unit.paragraphs.append(Paragraph(text=text, links=links))
    return unit if unit.paragraphs else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Parse an EUR-Lex Markdown export to JSON.")
    parser.add_argument("md", type=Path)
    parser.add_argument("--doc-id", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--layer", type=Layer, default=Layer.LEVEL_1)
    parser.add_argument("--language", default="en")
    parser.add_argument("--out", type=Path, default=Path("data/processed"))
    args = parser.parse_args(argv)
    doc = parse_eurlex_md(args.md.read_text(encoding="utf-8"), args.doc_id, args.title,
                          args.layer, args.language)  # fmt: skip
    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / f"{doc.doc_id}.json"
    target.write_text(doc.model_dump_json(indent=2), encoding="utf-8")
    kinds: dict[str, int] = {}
    for u in doc.units:
        kinds[u.kind.value] = kinds.get(u.kind.value, 0) + 1
    print(f"{target}: {len(doc.units)} units {kinds} (OJ {doc.version_date})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
