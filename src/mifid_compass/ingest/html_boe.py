"""Parser for consolidated legislation published on boe.es (``/buscar/act.php``).

Page structure (as of 2026):

- ``div#textoxslt`` holds the text, split into ``div.bloque`` blocks with a fragment id.
- Hierarchy blocks contain ``h4`` headings: ``titulo_num``/``titulo_tit``,
  ``capitulo_num``/``capitulo_tit``, ``seccion``, ``subseccion``.
- Article and provision blocks start with ``h5.articulo`` followed by ``p.parrafo`` /
  ``p.parrafo_2`` paragraphs. Amending provisions quote other acts inside
  ``blockquote.sangrado`` (those quotes may contain their own ``h5`` headings).
- Amendment history lives in ``blockquote > p.nota_pie``; version selectors in ``form``.

Usage:
    uv run python -m mifid_compass.ingest.html_boe data/raw/ley-6-2023-es.html \
        --doc-id ley-6-2023-es [--out data/processed]
"""

import argparse
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from bs4 import BeautifulSoup, Tag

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

BOE_BASE_URL = "https://www.boe.es"

_SKIP_P_CLASSES = {"bloque", "linkSubir", "nota_pie", "nota_pie_2", "firma_rey", "firma_ministro"}
_LATIN = r"(?:bis|ter|quater|quinquies|sexies|septies|octies|nonies|decies)"
_ARTICLE_RE = re.compile(rf"^Artículo\s+(\d+(?:\s+{_LATIN})?)\.?\s*(.*)$", re.IGNORECASE)
_PROVISION_RE = re.compile(
    r"^Disposici[oó]n\s+(adicional|transitoria|derogatoria|final)\s+(\S+?)\.\s*(.*)$",
    re.IGNORECASE,
)
_PROVISION_KIND = {
    "adicional": (UnitKind.ADDITIONAL_PROVISION, "da"),
    "transitoria": (UnitKind.TRANSITIONAL_PROVISION, "dt"),
    "derogatoria": (UnitKind.REPEALING_PROVISION, "dd"),
    "final": (UnitKind.FINAL_PROVISION, "df"),
}
_ROMAN_RE = re.compile(r"^[IVXLC]+$")
# Paragraph labels, from outermost to innermost.
_LABEL_RES: list[re.Pattern[str]] = [
    re.compile(rf"^(\d+(?:\s+{_LATIN})?)\.\s"),  # 1.
    re.compile(rf"^([a-zñ](?:\s+{_LATIN})?)\)\s"),  # a)
    re.compile(r"^(\d+\.?º)\s"),  # 1.º
]
_VERSION_RE = re.compile(r"Última actualización,? publicada el (\d{2}/\d{2}/\d{4})")

_UNITS = ["primera", "segunda", "tercera", "cuarta", "quinta",
          "sexta", "septima", "octava", "novena"]  # fmt: skip
_ORDINAL_SPECIAL = {"unica": 1, "decima": 10, "undecima": 11, "duodecima": 12, "vigesima": 20}
_TENS_PREFIXES = [("decimo", 10), ("vigesimo", 20), ("vigesima", 20)]


def _strip_accents(s: str) -> str:
    return s.translate(str.maketrans("áéíóú", "aeiou"))


def ordinal_to_int(word: str) -> int | None:
    """Spanish feminine ordinal ("primera", "decimotercera", "vigésima primera") to int."""
    w = _strip_accents(word.strip().lower()).replace(" ", "")
    if w in _ORDINAL_SPECIAL:
        return _ORDINAL_SPECIAL[w]
    if w in _UNITS:
        return _UNITS.index(w) + 1
    for prefix, tens in _TENS_PREFIXES:
        rest = w.removeprefix(prefix)
        if rest != w and rest in _UNITS:
            return tens + _UNITS.index(rest) + 1
    return None


def _clean(text: str) -> str:
    # get_text(" ") puts a space around inline links: "de 7 de enero , de" -> "enero, de"
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s+([,.;:)»])", r"\1", text).replace("( ", "(").replace("« ", "«")


def _anchor(block: Tag) -> str | None:
    value = block.get("id")
    return value if isinstance(value, str) else None


def _links(el: Tag) -> list[Link]:
    out = []
    for a in el.find_all("a", href=True):
        href = str(a["href"])
        if href.startswith("/"):
            href = BOE_BASE_URL + href
        out.append(Link(text=_clean(a.get_text(" ")), href=href))
    return out


@dataclass
class _ParagraphBuilder:
    """Tracks the label path so unlabelled continuation paragraphs inherit their ref."""

    path: list[str | None] = field(default_factory=lambda: [None] * len(_LABEL_RES))
    paragraphs: list[Paragraph] = field(default_factory=list)

    def add(self, text: str, links: list[Link], quoted: bool = False) -> None:
        if not text:
            return
        label = None
        if not quoted:
            for depth, rx in enumerate(_LABEL_RES):
                m = rx.match(text)
                if m:
                    label = m.group(1).replace(" ", "")
                    self.path[depth] = label
                    for d in range(depth + 1, len(self.path)):
                        self.path[d] = None
                    break
        ref = ".".join(p for p in self.path if p) or None
        self.paragraphs.append(
            Paragraph(text=text, label=label, ref=ref, quoted=quoted, links=links)
        )


def _table_text(table: Tag) -> str:
    rows = []
    for tr in table.find_all("tr"):
        cells = [_clean(c.get_text(" ")) for c in tr.find_all(["th", "td"])]
        rows.append(" | ".join(c for c in cells if c))
    return "\n".join(r for r in rows if r)


def _collect_body(block: Tag, heading: Tag | None) -> tuple[list[Paragraph], list[str]]:
    builder = _ParagraphBuilder()
    notes: list[str] = []

    def walk(container: Tag, quoted: bool) -> None:
        for child in container.children:
            if not isinstance(child, Tag) or child is heading:
                continue
            classes = set(child.get("class") or [])
            if child.name in {"form", "hr", "input", "label"}:
                continue
            if child.name == "blockquote":
                note_ps = child.find_all("p", class_=["nota_pie", "nota_pie_2"], recursive=False)
                notes.extend(_clean(p.get_text(" ")) for p in note_ps)
                walk(child, quoted=quoted or "sangrado" in classes)
            elif child.name == "table":
                builder.add(_table_text(child), _links(child), quoted)
            elif child.name in {"p", "h5", "h6"} and not classes & _SKIP_P_CLASSES:
                builder.add(_clean(child.get_text(" ")), _links(child), quoted)
            elif child.name == "div":
                walk(child, quoted)

    walk(block, quoted=False)
    return builder.paragraphs, notes


def _update_hierarchy(block: Tag, hierarchy: list[HierarchyNode]) -> bool:
    """Apply h4 headings in `block` to the running hierarchy. Returns True if any found."""
    order = [HierarchyLevel.TITLE, HierarchyLevel.CHAPTER, HierarchyLevel.SECTION,
             HierarchyLevel.SUBSECTION]  # fmt: skip
    found = False
    for h in block.find_all("h4", recursive=False):
        cls = set(h.get("class") or [])
        text = _clean(h.get_text(" "))
        if cls & {"titulo_tit", "capitulo_tit"}:
            if hierarchy:
                hierarchy[-1].title = text
            continue
        level = (
            HierarchyLevel.TITLE if "titulo_num" in cls
            else HierarchyLevel.CHAPTER if "capitulo_num" in cls
            else HierarchyLevel.SECTION if "seccion" in cls
            else HierarchyLevel.SUBSECTION if "subseccion" in cls
            else None
        )  # fmt: skip
        if level is None:
            continue
        found = True
        while hierarchy and order.index(hierarchy[-1].level) >= order.index(level):
            hierarchy.pop()
        label, title = text, None
        if level in {HierarchyLevel.SECTION, HierarchyLevel.SUBSECTION}:
            # "Sección 1.ª Disposiciones comunes..." -> label + title in one line
            m = re.match(r"^((?:Sub)?[Ss]ecci[oó]n\s+\S+)\s+(.*)$", text)
            if m:
                label, title = m.group(1), m.group(2)
        hierarchy.append(HierarchyNode(level=level, label=label, title=title))
    return found


def _preamble_units(block: Tag) -> list[LegalUnit]:
    """Split the preamble into one unit per roman-numbered part (I, II, ...)."""
    units: list[LegalUnit] = []
    current: LegalUnit | None = None
    for p in block.find_all("p", recursive=False):
        classes = set(p.get("class") or [])
        text = _clean(p.get_text(" "))
        if not text or classes & _SKIP_P_CLASSES:
            continue
        if "centro_redonda" in classes and _ROMAN_RE.match(text):
            current = LegalUnit(
                unit_id=f"preamble-{text}", kind=UnitKind.PREAMBLE, number=text,
                heading=f"Preámbulo {text}", anchor=_anchor(block),
            )  # fmt: skip
            units.append(current)
        elif current is not None:
            current.paragraphs.append(Paragraph(text=text, links=_links(p)))
    return units


def _unit_from_block(block: Tag, hierarchy: list[HierarchyNode]) -> LegalUnit | None:
    heading_el = block.find("h5", class_="articulo", recursive=False)
    if heading_el is None:
        return None
    heading = _clean(heading_el.get_text(" "))
    paragraphs, notes = _collect_body(block, heading_el)

    if m := _ARTICLE_RE.match(heading):
        number = re.sub(r"\s+", " ", m.group(1)).lower()
        unit_id = "art-" + number.replace(" ", "-")
        kind, title, path = UnitKind.ARTICLE, m.group(2).rstrip(".") or None, list(hierarchy)
    elif m := _PROVISION_RE.match(heading):
        kind, prefix = _PROVISION_KIND[m.group(1).lower()]
        number = m.group(2).lower()
        n = ordinal_to_int(number)
        unit_id = f"{prefix}-{n if n is not None else number}"
        title, path = m.group(3).rstrip(".") or None, []
    else:
        return None

    return LegalUnit(
        unit_id=unit_id, kind=kind, number=number, heading=heading, title=title,
        hierarchy=[h.model_copy() for h in path], paragraphs=paragraphs,
        amendment_notes=notes, anchor=_anchor(block),
    )  # fmt: skip


def parse_version_date(soup: BeautifulSoup) -> date | None:
    m = _VERSION_RE.search(soup.get_text(" "))
    return datetime.strptime(m.group(1), "%d/%m/%Y").date() if m else None


def parse_boe_html(
    html: bytes | str,
    doc_id: str,
    source_url: str | None = None,
    layer: Layer = Layer.NATIONAL,
) -> LegalDocument:
    soup = BeautifulSoup(html, "lxml")
    root = soup.find(id="textoxslt")
    if not isinstance(root, Tag):
        raise ValueError("Not a BOE consolidated text: #textoxslt not found")

    title_el = soup.find("h3", class_="documento-tit") or soup.title
    title = _clean(title_el.get_text(" ")) if title_el else doc_id
    title = re.sub(r"^BOE-A-\d{4}-\d+\s+", "", title).rstrip(".")

    units: list[LegalUnit] = []
    hierarchy: list[HierarchyNode] = []
    seen: dict[str, int] = {}
    for block in root.find_all("div", class_="bloque"):
        if _anchor(block) == "pr":
            units.extend(_preamble_units(block))
            continue
        if _update_hierarchy(block, hierarchy):
            continue
        unit = _unit_from_block(block, hierarchy)
        if unit is None:
            continue
        if unit.kind is not UnitKind.ARTICLE:
            hierarchy.clear()  # provisions sit outside the title/chapter tree
        # Guard against collisions (e.g. two "única" provisions of different kinds).
        if unit.unit_id in seen:
            seen[unit.unit_id] += 1
            unit.unit_id = f"{unit.unit_id}-{seen[unit.unit_id]}"
        else:
            seen[unit.unit_id] = 1
        units.append(unit)

    return LegalDocument(
        doc_id=doc_id, title=title, layer=layer, language="es", source_url=source_url,
        version_date=parse_version_date(soup), units=units,
    )  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Parse a BOE consolidated text to JSON.")
    parser.add_argument("html", type=Path)
    parser.add_argument("--doc-id", required=True)
    parser.add_argument("--source-url")
    parser.add_argument("--out", type=Path, default=Path("data/processed"))
    args = parser.parse_args(argv)

    doc = parse_boe_html(args.html.read_bytes(), args.doc_id, args.source_url)
    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / f"{doc.doc_id}.json"
    target.write_text(doc.model_dump_json(indent=2), encoding="utf-8")
    kinds: dict[str, int] = {}
    for u in doc.units:
        kinds[u.kind] = kinds.get(u.kind, 0) + 1
    print(f"{target}: {len(doc.units)} units {kinds} (version {doc.version_date})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
