"""Layout-aware line extraction for regulatory PDFs (PyMuPDF).

Turns a PDF into an ordered list of body-text `Line`s with font information, removing
what never belongs in an index: running headers/footers, page numbers, footnotes,
footnote markers (superscripts) and table-of-contents pages. Parsers then work on lines
and use `group_paragraphs` to rebuild paragraphs from vertical gaps.
"""

import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pymupdf

_DOT_LEADER_RE = re.compile(r"\.{6,}|…{3,}")
_PAGE_NUMBER_RE = re.compile(r"^\d{1,3}$")


@dataclass(frozen=True)
class Line:
    page: int  # 1-based
    x0: float
    y0: float
    x1: float
    y1: float
    size: float  # largest font size in the line (headings mix sizes)
    bold: bool
    italic: bool
    text: str


@dataclass
class Block:
    """A paragraph rebuilt from consecutive lines."""

    lines: list[Line] = field(default_factory=list)

    @property
    def text(self) -> str:
        return join_lines(line.text for line in self.lines)

    @property
    def first(self) -> Line:
        return self.lines[0]

    @property
    def bold(self) -> bool:
        return all(line.bold for line in self.lines)

    @property
    def starts_bold(self) -> bool:
        return self.lines[0].bold

    @property
    def italic(self) -> bool:
        return all(line.italic for line in self.lines)

    @property
    def size(self) -> float:
        return max(line.size for line in self.lines)


def ends_clause(text: str) -> bool:
    """True if a line ends where a new list item may legitimately start."""
    return text.rstrip().endswith((":", ";", ".", "?", "!")) or text.rstrip().endswith(
        ("; and", "; or", "; y", "; o")
    )


def join_lines(texts: Iterable[str]) -> str:
    out = ""
    for t in texts:
        t = t.strip()
        if not t:
            continue
        if out.endswith("-") and t[:1].islower() and not out.endswith(" -"):
            out = out[:-1] + t  # de-hyphenate "regu-" + "lation"
        else:
            out = f"{out} {t}" if out else t
    return re.sub(r"\s+", " ", out).strip()


def _span_flags(span: dict[str, object]) -> tuple[bool, bool]:
    font = str(span.get("font", ""))
    flags = int(span.get("flags", 0))  # type: ignore[call-overload]
    bold = "Bold" in font or bool(flags & 16)
    italic = "Italic" in font or "Oblique" in font or bool(flags & 2)
    return bold, italic


def _join_spans(spans: list[dict[str, object]]) -> str:
    """Concatenate spans, inserting a space where there is a physical gap between them."""
    out = ""
    prev_x1: float | None = None
    for span in spans:
        text = str(span["text"])
        bbox: tuple[float, float, float, float] = span["bbox"]  # type: ignore[assignment]
        x0, x1 = bbox[0], bbox[2]
        gap = prev_x1 is not None and x0 - prev_x1 > 1.5
        if out and gap and not out.endswith(" ") and not text.startswith(" "):
            out += " "
        out += text
        prev_x1 = x1
    return re.sub(r"\s+", " ", out).strip()


def body_font_size(doc: pymupdf.Document) -> float:
    sizes: Counter[float] = Counter()
    for page in doc:
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    sizes[round(span["size"], 1)] += len(span["text"].strip())
    return sizes.most_common(1)[0][0]


def extract_lines(
    source: Path | bytes,
    min_size_delta: float = 1.5,
    margin_top: float = 60.0,
    margin_bottom: float = 90.0,
) -> list[Line]:
    """Body lines in reading order (page, y, x), with noise removed.

    - spans smaller than ``body_size - min_size_delta`` are dropped (footnote markers,
      footnotes, small running footers); lines left empty disappear with them;
    - lines on the same baseline are merged ("19." + "Firms must ..." -> one line) and
      two-column tables are reflowed row by row (see `_reflow_page`);
    - page numbers in the top/bottom margins are dropped;
    - pages with 3+ dot-leader lines (tables of contents) are dropped.
    """
    doc = pymupdf.open(stream=source) if isinstance(source, bytes) else pymupdf.open(source)
    body = body_font_size(doc)
    out: list[Line] = []
    for page_index, page in enumerate(doc):
        height = page.rect.height
        raw: list[Line] = []
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                spans = [
                    s
                    for s in line["spans"]
                    if s["text"].strip() and s["size"] >= body - min_size_delta
                ]
                if not spans:
                    continue
                flags = [_span_flags(s) for s in spans if s["text"].strip()]
                x0, y0, x1, y1 = line["bbox"]
                raw.append(
                    Line(
                        page=page_index + 1,
                        x0=x0,
                        y0=y0,
                        x1=x1,
                        y1=y1,
                        size=round(max(s["size"] for s in spans), 1),
                        bold=all(b for b, _ in flags),
                        italic=all(i for _, i in flags),
                        text=_join_spans(spans),
                    )
                )
        if sum(1 for ln in raw if _DOT_LEADER_RE.search(ln.text)) >= 3:
            continue
        raw = [
            ln
            for ln in _reflow_page(raw)
            if not (
                _PAGE_NUMBER_RE.match(ln.text)
                and (ln.y0 < margin_top or ln.y0 > height - margin_bottom)
            )
        ]
        out.extend(raw)
    return out


def _combine(parts: list[Line], by_x: bool = False) -> Line:
    """Join lines into one; the longest part decides size and style.

    `by_x=True` orders parts left-to-right (parts sharing a baseline); otherwise they are
    ordered top-to-bottom, then left-to-right (stacked lines of one table cell).
    """
    key = (lambda ln: ln.x0) if by_x else (lambda ln: (ln.y0, ln.x0))
    parts = sorted(parts, key=key)
    main = max(parts, key=lambda ln: len(ln.text))
    return Line(
        page=main.page,
        x0=min(p.x0 for p in parts), y0=min(p.y0 for p in parts),
        x1=max(p.x1 for p in parts), y1=max(p.y1 for p in parts),
        size=main.size, bold=main.bold, italic=main.italic,
        text=" ".join(p.text for p in parts),
    )  # fmt: skip


def _merge_baselines(lines: list[Line], tolerance: float = 3.5) -> list[Line]:
    """Merge lines whose tops are within `tolerance` ("19." + "Firms must ..." -> one line)."""
    clusters: list[list[Line]] = []
    for ln in sorted(lines, key=lambda ln: ln.y0):
        if clusters and ln.y0 - clusters[-1][0].y0 <= tolerance:
            clusters[-1].append(ln)
        else:
            clusters.append([ln])
    return [_combine(c, by_x=True) for c in clusters]


def _stack(lines: list[Line], row_gap: float) -> list[list[Line]]:
    """Group the lines of one column into vertically contiguous cells."""
    cells: list[list[Line]] = []
    for ln in sorted(lines, key=lambda ln: ln.y0):
        if cells and ln.y0 - max(c.y1 for c in cells[-1]) <= row_gap:
            cells[-1].append(ln)
        else:
            cells.append([ln])
    return cells


def _table_rows(region: list[Line], split: float, row_gap: float) -> list[Line]:
    """Rebuild rows of a two-column region: rows = left/right cells overlapping vertically."""
    left = _merge_baselines([ln for ln in region if ln.x0 < split - 2])
    right = _merge_baselines([ln for ln in region if ln.x0 >= split - 2])
    cells = [(c, 0) for c in _stack(left, row_gap)] + [(c, 1) for c in _stack(right, row_gap)]
    cells.sort(key=lambda t: min(ln.y0 for ln in t[0]))
    rows: list[list[tuple[list[Line], int]]] = []
    bottom = -1.0
    for cell, col in cells:
        top = min(ln.y0 for ln in cell)
        if rows and top < bottom - 1:  # overlaps the current row
            rows[-1].append((cell, col))
        else:
            rows.append([(cell, col)])
            bottom = 0.0
        bottom = max(bottom, max(ln.y1 for ln in cell))
    out: list[Line] = []
    for row in rows:
        ordered = [_combine(c) for c, _ in sorted(row, key=lambda t: t[1])]
        out.append(_combine(ordered, by_x=True) if len(ordered) > 1 else ordered[0])
    return out


def _reflow_page(
    lines: list[Line], min_split: float = 180.0, near: float = 18.0, row_gap: float = 5.0
) -> list[Line]:
    """Merge baselines and reflow two-column regions (definition/abbreviation tables).

    Lines starting at x >= `min_split` form a right column; lines ending left of it and
    within `near` points vertically of a right-column line are its labels. Contiguous runs
    of such lines are rebuilt row by row ("label definition"), so multi-line labels no
    longer interleave with their definitions. A bold label placed left of the other labels
    (e.g. a "Definitions" heading) is emitted on its own line.
    """
    right_x = [ln.x0 for ln in lines if ln.x0 >= min_split]
    if not right_x:
        return _merge_baselines(lines)
    split = min(right_x)
    rights = [ln for ln in lines if ln.x0 >= split - 2]

    def member(ln: Line) -> bool:
        if ln.x0 >= split - 2:
            return True
        return ln.x1 <= split - 3 and any(r.y0 - near <= ln.y0 <= r.y1 + near for r in rights)

    ordered = sorted(lines, key=lambda ln: ln.y0)
    out: list[Line] = []
    region: list[Line] = []
    normal: list[Line] = []

    def flush_region() -> None:
        if not region:
            return
        plain_left = [ln.x0 for ln in region if ln.x0 < split - 2 and not ln.bold]
        min_left = min(plain_left) if plain_left else split
        headings = [ln for ln in region if ln.bold and ln.x0 < min_left - 10]
        body = [ln for ln in region if ln not in headings]
        out.extend(_merge_baselines(headings))
        out.extend(_table_rows(body, split, row_gap))
        region.clear()

    for ln in ordered:
        if member(ln):
            if normal:
                out.extend(_merge_baselines(normal))
                normal.clear()
            region.append(ln)
        else:
            flush_region()
            normal.append(ln)
    flush_region()
    out.extend(_merge_baselines(normal))
    return sorted(out, key=lambda ln: ln.y0)


def group_paragraphs(
    lines: Iterable[Line],
    starts_paragraph: Callable[[Line, Line], bool] = lambda _ln, _prev: False,
    gap: float = 5.0,
) -> list[Block]:
    """Group lines into paragraphs.

    A new paragraph starts when `starts_paragraph(line, previous_line)` is true, when the
    vertical gap to the previous line exceeds `gap`, or when the font size changes. Bold or
    italic changes alone do not split (lines often mix "Relevant legislation:" in bold with
    regular text). A page break splits only if the previous line closes a clause or the
    style changes, since body text often flows across pages.
    """
    blocks: list[Block] = []
    for ln in lines:
        prev = blocks[-1].lines[-1] if blocks else None
        new = (
            prev is None
            or starts_paragraph(ln, prev)
            or (ln.page == prev.page and ln.y0 - prev.y1 > gap)
            or (ln.page != prev.page and (ends_clause(prev.text) or ln.bold != prev.bold))
            or ln.size != prev.size
        )
        if new:
            blocks.append(Block())
        blocks[-1].lines.append(ln)
    return blocks


_MONTHS = {
    # English
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7,
    "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    # Spanish
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7,
    "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11,
    "diciembre": 12,
}  # fmt: skip
_DATE_RE = re.compile(r"(\d{1,2})\s+(?:de\s+)?([A-Za-zé]+)\s+(?:de\s+)?(\d{4})", re.IGNORECASE)


def parse_text_date(text: str) -> date | None:
    """'3 October 2019', '18 de junio 2026', '9 de diciembre de 2025' -> date."""
    m = _DATE_RE.search(text)
    if not m:
        return None
    month = _MONTHS.get(m.group(2).lower())
    return date(int(m.group(3)), month, int(m.group(1))) if month else None
