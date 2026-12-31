"""Parser for supervisory Q&A PDFs: one `LegalUnit` (kind ``qa``) per question-answer pair.

Two layouts are supported through profiles:

- ``esma``  ESMA35-43-349: sections "2 Suitability and appropriateness [Last update: ...]"
  (16 pt bold), "Question 5 [Last update: 3 October 2019]" (bold), the question in italics,
  "Answer 5" (bold), then the answer. Cited as "Q&A 2.5" (section.question).
- ``cnmv``  CNMV FAQ MiFID II: sections "3. INCENTIVOS (Última actualización: ...)" (14 pt),
  questions "3.4 ¿...? (Última actualización: 18 junio 2026)", answers after
  "Respuesta CNMV".

Each unit has: `number` "2.5", `title` = question, `heading` = "Q&A 2.5. <question>",
paragraphs = answer, `version_date` = the question's last update, hierarchy = section.

Usage:
    uv run python -m mifid_compass.ingest.pdf_qa data/raw/esma-qa-investor-protection.pdf \
        --profile esma --doc-id esma-qa-investor-protection --title "ESMA Q&As ..."
"""

import argparse
import re
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.pdf_layout import (
    Block,
    Line,
    ends_clause,
    extract_lines,
    group_paragraphs,
    parse_text_date,
)
from mifid_compass.ingest.schema import (
    HierarchyLevel,
    HierarchyNode,
    LegalDocument,
    LegalUnit,
    Paragraph,
    UnitKind,
)

_BULLET_RE = re.compile(r"^(?:[•▪◦\-\u2013]|\(?[a-z]{1,2}\)|\(?[ivx]+\)|\d{1,2}\))\s")


class Profile(StrEnum):
    ESMA = "esma"
    CNMV = "cnmv"


@dataclass
class _Question:
    section: str
    number: str  # within section
    page: int
    question: list[str]
    answer: list[Paragraph]
    updated: str | None = None


_ESMA_SECTION_RE = re.compile(r"^(\d{1,2})\s+(.+?)\s*\[Last update:\s*(.+?)\]?$")
_ESMA_QUESTION_RE = re.compile(r"^Question\s+(\d+)\s*(?:\[Last update:\s*(.+?)\])?\s*$")
_ESMA_ANSWER_RE = re.compile(r"^Answer\s+(\d+)\s*$")

_CNMV_SECTION_RE = re.compile(
    r"^(\d{1,2})\.?\s*([A-ZÁÉÍÓÚÑ].+?)(?:\s*\(Última actualización:?\s*([^)]+?)\)?)?$"
)
_CNMV_QUESTION_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.?\s+(.*)$")
_CNMV_ANSWER_RE = re.compile(r"^Respuesta CNMV:?\s*(.*)$")
_CNMV_UPDATE_RE = re.compile(r"\(Última actualización:?\s*([^)]*)\)\s*$")


def _starts(ln: Line, prev: Line) -> bool:
    if _ESMA_QUESTION_RE.match(ln.text) or _ESMA_ANSWER_RE.match(ln.text):
        return True
    if _CNMV_ANSWER_RE.match(ln.text) or _CNMV_QUESTION_RE.match(ln.text):
        return True
    return bool(_BULLET_RE.match(ln.text)) and (ends_clause(prev.text) or ln.x0 < prev.x0 - 2)


def _section_node(number: str, title: str, updated: str | None) -> HierarchyNode:
    label = f"{number}"
    if updated:
        title = f"{title} (last update: {updated})"
    return HierarchyNode(level=HierarchyLevel.SECTION, label=label, title=title)


def _parse_esma(
    blocks: list[Block], body_size: float
) -> tuple[list[_Question], dict[str, HierarchyNode]]:
    questions: list[_Question] = []
    sections: dict[str, HierarchyNode] = {}
    section: str | None = None
    current: _Question | None = None
    in_answer = False
    for block in blocks:
        text = block.text
        if block.size >= body_size + 3 and (m := _ESMA_SECTION_RE.match(text)):
            section = m.group(1)
            sections[section] = _section_node(section, m.group(2), m.group(3))
            current, in_answer = None, False
            continue
        if section is None:
            continue  # cover, table of questions, introduction
        if block.starts_bold and (m := _ESMA_QUESTION_RE.match(text)):
            current = _Question(section, m.group(1), block.first.page, [], [], m.group(2))
            questions.append(current)
            in_answer = False
            continue
        if block.starts_bold and _ESMA_ANSWER_RE.match(text):
            in_answer = True
            continue
        if current is None:
            continue
        if in_answer:
            current.answer.append(Paragraph(text=text))
        else:
            current.question.append(text)
    return questions, sections


def _parse_cnmv(
    blocks: list[Block], body_size: float
) -> tuple[list[_Question], dict[str, HierarchyNode]]:
    questions: list[_Question] = []
    sections: dict[str, HierarchyNode] = {}
    section: str | None = None
    current: _Question | None = None
    in_answer = False
    seen: set[tuple[str, str]] = set()
    section_text: str | None = None  # heading text, kept to re-attach a wrapped date
    for block in blocks:
        text = block.text
        if block.size >= body_size + 2 and (m := _CNMV_SECTION_RE.match(text)):
            section, section_text = m.group(1), text
            sections[section] = _section_node(section, m.group(2).strip(), m.group(3))
            current, in_answer = None, False
            continue
        if section is None:
            continue
        if (
            current is None
            and section_text
            and section_text.count("(") > section_text.count(")")
            and text.endswith(")")
            and not _CNMV_QUESTION_RE.match(text)
        ):
            # "2. OBLIGACIONES ... (Última actualización: 18 de" + "junio 2026)"
            if m := _CNMV_SECTION_RE.match(f"{section_text} {text}"):
                sections[section] = _section_node(section, m.group(2).strip(), m.group(3))
            section_text = None
            continue
        section_text = None
        m = _CNMV_QUESTION_RE.match(text)
        if m and m.group(1) == section and (section, m.group(2)) not in seen:
            seen.add((section, m.group(2)))
            current = _Question(section, m.group(2), block.first.page, [m.group(3)], [])
            questions.append(current)
            in_answer = False
            continue
        if m_ans := _CNMV_ANSWER_RE.match(text):
            in_answer = True
            if current is not None and m_ans.group(1):
                current.answer.append(Paragraph(text=m_ans.group(1)))
            continue
        if current is None:
            continue
        if in_answer:
            current.answer.append(Paragraph(text=text))
        else:
            current.question.append(text)
    for q in questions:
        q_text = " ".join(q.question)
        if m := _CNMV_UPDATE_RE.search(q_text):
            q.updated = m.group(1)
            q.question = [q_text[: m.start()].strip()]
    return questions, sections


def parse_qa_pdf(
    source: Path | bytes,
    profile: Profile,
    doc_id: str,
    title: str,
    source_url: str | None = None,
    language: str | None = None,
) -> LegalDocument:
    lines = extract_lines(source)
    if not lines:
        raise ValueError("No text found in PDF")
    sizes = [ln.size for ln in lines]
    body_size = max(set(sizes), key=sizes.count)
    blocks = group_paragraphs(lines, _starts)

    if profile is Profile.ESMA:
        questions, sections = _parse_esma(blocks, body_size)
        prefix, lang = "Q&A", language or "en"
    else:
        questions, sections = _parse_cnmv(blocks, body_size)
        prefix, lang = "P&R", language or "es"

    units: list[LegalUnit] = []
    seen_ids: set[str] = set()
    for q in questions:
        number = f"{q.section}.{q.number}"
        unit_id = f"q-{number}"
        if unit_id in seen_ids or not q.answer:
            continue
        seen_ids.add(unit_id)
        question = " ".join(q.question).strip()
        units.append(
            LegalUnit(
                unit_id=unit_id,
                kind=UnitKind.QA,
                number=number,
                heading=f"{prefix} {number}. {question}",
                title=question,
                hierarchy=[sections[q.section].model_copy()] if q.section in sections else [],
                paragraphs=q.answer,
                anchor=f"p{q.page}",
                version_date=parse_text_date(q.updated) if q.updated else None,
            )
        )

    return LegalDocument(
        doc_id=doc_id,
        title=title,
        layer=Layer.LEVEL_3_QA,
        language=lang,
        source_url=source_url,
        version_date=max((u.version_date for u in units if u.version_date), default=None),
        units=units,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Parse a supervisory Q&A PDF to JSON.")
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--profile", type=Profile, choices=list(Profile), required=True)
    parser.add_argument("--doc-id", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--out", type=Path, default=Path("data/processed"))
    args = parser.parse_args(argv)
    doc = parse_qa_pdf(args.pdf, args.profile, args.doc_id, args.title)
    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / f"{doc.doc_id}.json"
    target.write_text(doc.model_dump_json(indent=2), encoding="utf-8")
    print(f"{target}: {len(doc.units)} Q&As (latest update {doc.version_date})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
