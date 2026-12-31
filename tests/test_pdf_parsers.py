from datetime import date
from pathlib import Path

import pytest

from mifid_compass.chunking.structural import ChunkRole, chunk_document
from mifid_compass.ingest.pdf_guidelines import parse_guidelines_pdf
from mifid_compass.ingest.pdf_layout import extract_lines, parse_text_date
from mifid_compass.ingest.pdf_qa import Profile, parse_qa_pdf
from mifid_compass.ingest.schema import UnitKind
from tests.pdf_factory import FOOTNOTE, Text, build_pdf, para

RAW = Path(__file__).resolve().parents[1] / "data" / "raw"


# --- layout ---------------------------------------------------------------------------------


def test_extractor_drops_noise_and_merges_baselines() -> None:
    pdf = build_pdf(
        [
            [Text("Contents", bold=True), Text("I. Scope ............ 2"),
             Text("II. Purpose ......... 3"), Text("III. Other .......... 4")],
            [Text("19."), Text("Firms must establish policies.", x=99, gap=0),
             Text("1 A footnote that must disappear.", size=FOOTNOTE, gap=40)],
        ]
    )  # fmt: skip
    texts = [ln.text for ln in extract_lines(pdf)]
    assert texts == ["19. Firms must establish policies."]  # TOC page, footer, page no. gone


def test_two_column_table_is_reflowed_by_row() -> None:
    pdf = build_pdf(
        [
            [
                Text("Commission Delegated", x=106),
                Text("Commission Delegated Regulation (EU) 2021/1253", x=235, gap=0),
                Text("Regulation 2021/1253", x=106),
                Text("of 21 April 2021 amending Regulation 2017/565.", x=235, gap=0),
                Text("ESMA Regulation", x=106, gap=27),
                Text("Regulation (EU) No 1095/2010.", x=235, gap=0),
            ]
        ]
    )
    assert [ln.text for ln in extract_lines(pdf)] == [
        "Commission Delegated Regulation 2021/1253 Commission Delegated Regulation (EU) "
        "2021/1253 of 21 April 2021 amending Regulation 2017/565.",
        "ESMA Regulation Regulation (EU) No 1095/2010.",
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [("[Last update: 3 October 2019]", date(2019, 10, 3)),
     ("(Última actualización: 18 de junio 2026)", date(2026, 6, 18)),
     ("9 de diciembre de 2025", date(2025, 12, 9)), ("no date", None)],
)  # fmt: skip
def test_parse_text_date(text: str, expected: date | None) -> None:
    assert parse_text_date(text) == expected


# --- guidelines -----------------------------------------------------------------------------

GUIDELINES = build_pdf(
    [
        [Text("Guidelines", size=28, bold=True), para("ESMA00-00-0000")],
        [
            Text("I. Scope", bold=True),
            para("Who?", bold=True),
            para("1. These guidelines apply to:"),
            para("a. Competent Authorities; and", x=95),
            para("b. Firms.", x=95),
            para("V. Guidelines on suitability", bold=True),
            para("Arrangements necessary to understand clients", bold=True),
            para("Relevant legislation: Articles 16(2) and 25(2) of MiFID II.", bold=True),
            para("General guideline 2", italic=True),
            para("19."),
            Text("Firms must establish adequate policies and", x=99, gap=0),
            Text("procedures (see the elements in (b) of the", x=99),
            Text("Annex) to understand their clients.", x=99),
            para("Supporting guidelines", italic=True),
            para("20. Firms could use questionnaires:"),
            para("- completed by their clients;", x=99),
        ],
        [Text("- or during discussions.", x=99, gap=0), para("21. Firms should be clear.")],
    ]
)


def test_guidelines_units_and_paragraph_refs() -> None:
    doc = parse_guidelines_pdf(GUIDELINES, "gl", "Test guidelines")
    assert [u.heading for u in doc.units] == [
        "Who?",
        "Arrangements necessary to understand clients",
    ]
    scope, suit = doc.units
    assert [(p.label, p.ref) for p in scope.paragraphs] == [("1", "1"), ("a", "1.a"), ("b", "1.b")]
    assert suit.kind is UnitKind.GUIDELINE and suit.number == "2"
    assert [h.label for h in suit.hierarchy] == ["V."]
    assert [p.ref for p in suit.paragraphs] == [None, "19", "20", "20", "20", "21"]
    # wrapped "(b) of the" stays inside paragraph 19; bullet across a page break is kept
    assert suit.paragraphs[1].text.endswith("(b) of the Annex) to understand their clients.")
    assert suit.paragraphs[4].text == "- or during discussions."


def test_guidelines_chunk_citations() -> None:
    doc = parse_guidelines_pdf(GUIDELINES, "gl", "Test guidelines")
    children = [c for c in chunk_document(doc) if c.role is ChunkRole.CHILD]
    assert children[-1].citation == "¶19-21"


# --- Q&A ------------------------------------------------------------------------------------

ESMA_QA = build_pdf(
    [
        [Text("Table of questions", size=16, bold=True), para("1 Best execution ... ignored")],
        [
            Text("1 Best execution [Last update: 3 October 2019]", size=16, bold=True),
            para("Question 1 [Last update: 10 October 2016]", bold=True),
            para("How should firms understand", italic=True),
            Text('"reasonable steps"?', italic=True),
            para("Answer 1", bold=True),
            para("MiFID I required firms to take all reasonable steps."),
            para("Whilst firms remain subject to the same obligation."),
            para("Question 2", bold=True),
            para("Is a single venue allowed?", italic=True),
            para("Answer 2", bold=True),
            para("Yes, if firms can demonstrate it."),
        ],
    ]
)

CNMV_QA = build_pdf(
    [
        [
            Text("1. INTRODUCCIÓN", x=85, size=14),
            para("La CNMV mantiene contactos con el sector.", x=99),
            Text("3. INCENTIVOS (Última actualización: 18 de", x=85, size=14, gap=40),
            Text("junio 2026)", x=103),
            para("3.1 ¿Es aplicable el régimen de incentivos? (Última", x=106),
            Text("actualización: 13 julio 2018)", x=106),
            para("Respuesta CNMV", x=112),
            para("La CNMV considera que sí.", x=112),
            para("3.2 (Eliminada: 18 junio 2026)", x=106),
            para("3.3 ¿Y en la gestión de carteras? (Última actualización: 18 junio 2026)", x=106),
            para("Respuesta CNMV:", x=112),
            para("- Primer punto;", x=112),
            para("- Segundo punto.", x=112),
        ]
    ]
)


def test_esma_qa() -> None:
    doc = parse_qa_pdf(ESMA_QA, Profile.ESMA, "esma-qa", "ESMA Q&As")
    q1, q2 = doc.units
    assert q1.unit_id == "q-1.1" and q1.kind is UnitKind.QA
    assert q1.title == 'How should firms understand "reasonable steps"?'
    assert q1.version_date == date(2016, 10, 10) and q2.version_date is None
    assert len(q1.paragraphs) == 2
    assert q1.hierarchy[0].title == "Best execution (last update: 3 October 2019)"
    assert q2.heading == "Q&A 1.2. Is a single venue allowed?"
    assert doc.language == "en" and doc.version_date == date(2016, 10, 10)


def test_cnmv_qa_skips_intro_and_deleted_questions() -> None:
    doc = parse_qa_pdf(CNMV_QA, Profile.CNMV, "cnmv", "CNMV P&R")
    assert [u.number for u in doc.units] == ["3.1", "3.3"]
    q1, q3 = doc.units
    assert q1.title == "¿Es aplicable el régimen de incentivos?"
    assert q1.version_date == date(2018, 7, 13)
    assert q1.hierarchy[0].title == "INCENTIVOS (last update: 18 de junio 2026)"
    assert [p.text for p in q3.paragraphs] == ["- Primer punto;", "- Segundo punto."]
    citations = {c.citation for c in chunk_document(doc)}
    assert citations == {"P&R 3.1", "P&R 3.3"}


# --- real documents (only when downloaded) ----------------------------------------------------


@pytest.mark.parametrize(
    ("doc_id", "max_para"),
    [("esma-suitability-guidelines", 112), ("esma-product-governance-guidelines", 96)],
)
def test_real_guidelines_have_all_paragraphs(doc_id: str, max_para: int) -> None:
    path = RAW / f"{doc_id}.pdf"
    if not path.exists():
        pytest.skip("run the downloader first")
    doc = parse_guidelines_pdf(path, doc_id, doc_id)
    labels = [
        int(p.label) for u in doc.units for p in u.paragraphs if p.label and p.label.isdigit()
    ]
    assert labels == list(range(1, max_para + 1))


@pytest.mark.parametrize(
    ("doc_id", "profile", "expected"),
    [("esma-qa-investor-protection", Profile.ESMA, 151), ("cnmv-faq-mifid2-es", Profile.CNMV, 105)],
)
def test_real_qa_counts(doc_id: str, profile: Profile, expected: int) -> None:
    path = RAW / f"{doc_id}.pdf"
    if not path.exists():
        pytest.skip("run the downloader first")
    doc = parse_qa_pdf(path, profile, doc_id, doc_id)
    assert len(doc.units) == expected
    assert all(u.paragraphs and u.title for u in doc.units)
