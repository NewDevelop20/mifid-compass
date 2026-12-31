"""Generic parser for ESMA / CESR Q&A documents exported to Markdown (files in `sources/`).

ESMA has used several templates over the years; per document the parser recognises:

- ``Q5.1 <question>`` / ``A5.1 <answer>``           (MAR, BMR, SSR, prospectus, ...)
- ``Question 3 [last update 1 June 2016]: <question>`` + optional ``Answer 3:``
- ``Question 1: <title> Date last updated: ...`` + ``Question: ...`` + ``Answer: ...``
- ``Q1 <question>`` (CESR)

Questions numbered within a section ("### 5. Questions and Answers on ...") get the
section as prefix (``5.1``). Each pair becomes a `LegalUnit` of kind ``qa`` with the
question as `title` and its last-update date. Tables of contents, summary tables and
dot-leader lines are skipped.

Documents with no recognisable markers fall back to one unit per numbered section, so
their content is still indexed (with coarser citations).

Usage:
    uv run python -m mifid_compass.ingest.md_qa sources/esma35-36-794_....md --doc-id x --title x
"""

import argparse
import itertools
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.pdf_layout import parse_text_date
from mifid_compass.ingest.schema import (
    HierarchyLevel,
    HierarchyNode,
    LegalDocument,
    LegalUnit,
    Link,
    Paragraph,
    UnitKind,
)

_NUM = r"(\d{1,3}(?:\.\d{1,3})*)"
_Q_SHORT_RE = re.compile(rf"^\*{{0,2}}Q\s?{_NUM}\*{{0,2}}[:.)]?\s+(.+)$")
_A_SHORT_RE = re.compile(rf"^\*{{0,2}}A\s?{_NUM}\*{{0,2}}[:.)]?\s*(.*)$")
# optional topic prefix: "TR Question 5", "General Question 3", "General Answers 4" (EMIR, CSDR)
_PREFIX = r"(?:([A-Z][A-Za-z]{1,12})\s+)?"
_Q_LONG_RE = re.compile(
    rf"^\*{{0,2}}{_PREFIX}Questions?\s+{_NUM}\*{{0,2}}\s*(?:\[([^\]]*)\])?\s*[:.\-–]?\s*(.*)$"
)
_A_LONG_RE = re.compile(
    rf"^\*{{0,2}}{_PREFIX}Answers?(?:\s+{_NUM}[a-z]?)?\*{{0,2}}\s*[:.]?\s*(.*)$"
)
_Q_INLINE_RE = re.compile(r"^\*{0,2}Question\*{0,2}\s*:\s*(.+)$", re.IGNORECASE)
_SECTION_RE = re.compile(r"^#{1,6}\s+(\d{1,2}|[IVX]{1,5})\.?\s+(.+)$")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$")
_DATE_HINT_RE = re.compile(
    r"(?:last\s+update[d]?|updated|date last updated)\s*:?\s*"
    r"([0-9]{1,2}[ /.][A-Za-z0-9]+[ /.][0-9]{4})",
    re.IGNORECASE,
)
_NUMERIC_DATE_RE = re.compile(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})")
_TOC_RE = re.compile(r"_{5,}|\.{6,}|…{3,}")
_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")
_TOC_HEADING_RE = re.compile(r"table of contents|^contents$|summary table|^index$", re.IGNORECASE)


@dataclass
class _QA:
    number: str
    topic: str | None = None  # topic prefix ("TR") or reset group ("2")
    question: list[str] = field(default_factory=list)
    answer: list[str] = field(default_factory=list)
    updated: str | None = None
    section: HierarchyNode | None = None
    in_answer: bool = False


def _clean(text: str) -> tuple[str, list[Link]]:
    links = [Link(text=t, href=h) for t, h in _LINK_RE.findall(text)]
    text = _LINK_RE.sub(r"\1", text)
    text = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", text)
    return re.sub(r"\s+", " ", text).strip(), links


def _date(text: str | None):  # type: ignore[no-untyped-def]
    if not text:
        return None
    if d := parse_text_date(text):
        return d
    if m := _NUMERIC_DATE_RE.search(text):
        from datetime import date

        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def _body_lines(md: str) -> list[str]:
    """Non-empty content lines, without comments, TOC/summary tables and dot leaders."""
    out: list[str] = []
    skipping = False
    for raw in md.splitlines():
        line = raw.strip()
        if not line or line.startswith("<!--") or line == "---":
            continue
        if m := _HEADING_RE.match(line):
            skipping = bool(_TOC_HEADING_RE.search(m.group(1).strip("* ")))
            if not skipping:
                out.append(line)
            continue
        if line.startswith("|") or _TOC_RE.search(line):
            continue
        skipping = False  # a TOC ends at the first line without dot leaders
        out.append(line)
    return out


def _detect_style(lines: list[str]) -> str | None:
    counts = {
        "short": sum(1 for ln in lines if _Q_SHORT_RE.match(ln)),
        "long": sum(1 for ln in lines if _Q_LONG_RE.match(ln)),
    }
    style, n = max(counts.items(), key=lambda kv: kv[1])
    return style if n >= 3 else None


def _merge_headings(lines: list[str]) -> list[str]:
    """Join consecutive heading lines ("### 5. Questions and Answers on the" + "### ...")."""
    out: list[str] = []
    for ln in lines:
        if out and ln.startswith("#") and out[-1].startswith("#") and not _SECTION_RE.match(ln):
            out[-1] = f"{out[-1]} {ln.lstrip('# ').strip()}"
        else:
            out.append(ln)
    return out


def _parse_qas(lines: list[str], style: str) -> list[_QA]:
    q_re = _Q_SHORT_RE if style == "short" else _Q_LONG_RE
    qas: list[_QA] = []
    section: HierarchyNode | None = None
    current: _QA | None = None
    for line in lines:
        if (m := _SECTION_RE.match(line)) and not q_re.match(line.lstrip("# ")):
            title, _ = _clean(m.group(2))
            section = HierarchyNode(level=HierarchyLevel.SECTION, label=m.group(1), title=title)
            current = None
            continue
        body = line.lstrip("# ").strip() if line.startswith("#") else line
        if m := q_re.match(body):
            if style == "long":
                topic, number, updated, rest = m.group(1), m.group(2), m.group(3), m.group(4)
            else:
                topic, number, updated, rest = None, m.group(1), None, m.group(2)
            current = _QA(number=number, section=section, updated=updated, topic=topic)
            if rest:
                current.question.append(rest)
            qas.append(current)
            continue
        if current is None:
            continue
        if style == "short" and (m := _A_SHORT_RE.match(body)):
            current.in_answer = True
            if m.group(2):
                current.answer.append(m.group(2))
            continue
        if m := _A_LONG_RE.match(body):
            current.in_answer = True
            if m.group(3):
                current.answer.append(m.group(3))
            continue
        if not current.in_answer and (m := _Q_INLINE_RE.match(body)):
            current.question = [*current.question, m.group(1)]  # "Question: <text>"
            continue
        if current.in_answer:
            current.answer.append(line)
        elif not current.question or not current.question[-1].rstrip().endswith("?"):
            # question text continues until it ends with "?" (or an answer marker appears)
            if len(current.question) < 4:
                current.question.append(line)
            else:
                current.in_answer = True
                current.answer.append(line)
        else:
            current.in_answer = True
            current.answer.append(line)
    return qas


def _assign_groups(qas: list[_QA]) -> None:
    """Numbering that restarts (1, 2, 3, 1, 2, ...) within one section -> numbered groups.

    Used when the topic headings were lost (e.g. in PDF->Markdown conversion): questions
    become "<group>.<n>" so ids stay unique and citations stay short.
    """
    by_key: dict[tuple[str | None, str | None], list[_QA]] = {}
    for qa in qas:
        if qa.number.isdigit() and qa.topic is None:
            by_key.setdefault((qa.topic, qa.section.label if qa.section else None), []).append(qa)
    for group_qas in by_key.values():
        nums = [int(q.number) for q in group_qas]
        if not any(b <= a for a, b in itertools.pairwise(nums)):
            continue
        group, prev = 1, 0
        for qa, n in zip(group_qas, nums, strict=True):
            if n <= prev:
                group += 1
            prev = n
            qa.topic = str(group)


def _qa_units(qas: list[_QA], prefix: str) -> list[LegalUnit]:
    units: list[LegalUnit] = []
    seen: dict[str, int] = {}
    _assign_groups(qas)
    for qa in qas:
        if not qa.answer:
            continue
        number = qa.number
        if qa.topic:
            number = f"{qa.topic}.{number}" if qa.topic.isdigit() else f"{qa.topic} {number}"
        elif "." not in number and qa.section and qa.section.label.isdigit():
            number = f"{qa.section.label}.{number}"
        if number in seen:  # numbering restarts in unnumbered sections
            seen[number] += 1
            number = f"{number}-{seen[number]}"
        else:
            seen[number] = 1
        question, _ = _clean(" ".join(qa.question))
        hint = _DATE_HINT_RE.search(question)
        updated = qa.updated or (hint.group(1) if hint else None)
        question = _DATE_HINT_RE.sub("", question).strip(" :-–")
        question = re.sub(r"^\[?\s*last update[^\]]*\]\s*:?", "", question, flags=re.I).strip()
        paragraphs = []
        for text in qa.answer:
            clean, links = _clean(text.lstrip("# ").strip())
            if clean:
                paragraphs.append(Paragraph(text=clean, links=links))
        units.append(
            LegalUnit(
                unit_id="q-" + re.sub(r"[^a-z0-9.\-]+", "-", number.lower()),
                kind=UnitKind.QA,
                number=number,
                heading=f"{prefix} {number}. {question}".strip(),
                title=question or None,
                hierarchy=[qa.section.model_copy()] if qa.section else [],
                paragraphs=paragraphs,
                version_date=_date(updated),
            )
        )
    return units


def _section_units(lines: list[str]) -> list[LegalUnit]:
    """Fallback: one unit per heading, for documents without Q&A markers."""
    units: list[LegalUnit] = []
    current: LegalUnit | None = None
    for line in lines:
        if m := _HEADING_RE.match(line):
            heading, _ = _clean(m.group(1))
            current = LegalUnit(unit_id=f"s-{len(units) + 1:03d}", kind=UnitKind.GUIDELINE,
                                heading=heading, title=heading)  # fmt: skip
            units.append(current)
            continue
        if current is None:
            continue
        text, links = _clean(line)
        if text:
            current.paragraphs.append(Paragraph(text=text, links=links))
    return [u for u in units if u.paragraphs]


def parse_md_qa(
    md: str,
    doc_id: str,
    title: str,
    language: str = "en",
    source_url: str | None = None,
    prefix: str = "Q&A",
) -> LegalDocument:
    if source_url is None and (m := re.search(r"<!--\s*Source:\s*(\S+)\s*-->", md)):
        source_url = m.group(1)
    lines = _merge_headings(_body_lines(md))
    style = _detect_style(lines)
    units = _qa_units(_parse_qas(lines, style), prefix) if style else []
    if len(units) < 3:
        units = _section_units(lines)
    dates = [u.version_date for u in units if u.version_date]
    return LegalDocument(
        doc_id=doc_id, title=title, layer=Layer.LEVEL_3_QA, language=language,
        source_url=source_url, version_date=max(dates) if dates else None, units=units,
    )  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Parse an ESMA/CESR Q&A Markdown export.")
    parser.add_argument("md", type=Path)
    parser.add_argument("--doc-id", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--out", type=Path, default=Path("data/processed"))
    args = parser.parse_args(argv)
    doc = parse_md_qa(args.md.read_text(encoding="utf-8"), args.doc_id, args.title)
    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / f"{doc.doc_id}.json"
    target.write_text(doc.model_dump_json(indent=2), encoding="utf-8")
    kinds = {k: sum(1 for u in doc.units if u.kind == k) for k in {u.kind for u in doc.units}}
    print(f"{target}: {len(doc.units)} units {kinds}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
