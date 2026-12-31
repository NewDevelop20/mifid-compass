from datetime import date
from pathlib import Path

import pytest

from mifid_compass.ingest.manifest import IndexScope, load_manifest
from mifid_compass.ingest.md_qa import parse_md_qa
from mifid_compass.ingest.schema import UnitKind

ROOT = Path(__file__).resolve().parents[1]

SHORT = """<!-- Source: https://www.esma.europa.eu/x.pdf -->
# Technical Q&As on product intervention

### Table of Contents

1. Purpose ........................ 3
5. Questions and Answers ........... 5

### 1. Purpose and status

These Q&As promote convergence.

| Subject | Q | Topic | Updated |
| --- | --- | --- | --- |

### 5. Questions and Answers on the prohibition of the

### marketing of binary options

Existing contracts Updated: 01 June 2018

Q5.1 How should firms apply these restrictions to existing accounts?

A5.1 The prohibition applies from the date of application.

Firms are not required to apply the measures to CFDs sold before.

Q5.2 What is considered "payments for the purpose of entering into a CFD"?

A5.2 The definition of initial margin refers to payments.

Q5.3 What is the sum of funds?

A5.3 Cash only.
"""

LONG = """# Q&A relating to CFDs

### 4 Questions and answers

Question 1 [last update 8 April 2016]: Can an online firm be authorised?

Answer 1:

1. NCAs should assess the application carefully.

Question 2 [last update 8 April 2016]: Under what circumstances could it be refused

when the business model is unsuitable?

Answer 2:

2. Where the model creates conflicts.

This section identifies business model characteristics.

Question 1 [last update 25 July 2016]: What aspects of appropriateness should NCAs check?

Answer 1:

3. The information gathered.

TR Question 1 [last update 21 May 2014]: Who reports to trade repositories?

TR Answer 1: Both counterparties.
"""

OLD = """# Q&A on MiFID Investor Protection

### Contents

Question 1: Client profile review ____________ 5 Question 2: Appropriateness _______ 6

IV. Questions and answers

Question 1: Article 19(4) of MiFID - Client profile review Date last updated: April 2008

Question: How can a firm rely on information provided by the customer?

Answer: It should keep the profile under review.

Question 2: Article 19(5) - Appropriateness Date last updated: 15/04/2008

Question: Can a client proceed after a warning?

Answer: It is for the firm to decide.

Question 3: Execution only Date last updated: April 2008

Question: Is a warning needed?

Answer: Yes.
"""

NO_MARKERS = """# Q&As on commodity derivatives

### 1. Position limits

Should positions with different maturities be netted?

They should sum all individual positions.

### 2. Exemptions

How should non-EU entities be treated?

They may apply for an exemption.
"""


def test_short_markers_with_numbered_sections() -> None:
    doc = parse_md_qa(SHORT, "pi", "Product intervention")
    assert doc.source_url == "https://www.esma.europa.eu/x.pdf"
    assert [u.unit_id for u in doc.units] == ["q-5.1", "q-5.2", "q-5.3"]
    q1 = doc.units[0]
    assert q1.kind is UnitKind.QA
    assert q1.title == "How should firms apply these restrictions to existing accounts?"
    assert [p.text for p in q1.paragraphs] == [
        "The prohibition applies from the date of application.",
        "Firms are not required to apply the measures to CFDs sold before.",
    ]
    assert (
        q1.hierarchy[0].title
        == "Questions and Answers on the prohibition of the marketing of binary options"
    )


def test_long_markers_restarts_prefixes_and_dates() -> None:
    doc = parse_md_qa(LONG, "cfd", "CFDs")
    ids = [u.unit_id for u in doc.units]
    assert ids == ["q-1.1", "q-1.2", "q-2.1", "q-tr-1"]  # numbering restart -> groups
    q12 = doc.get("q-1.2")
    assert (
        q12.title
        == "Under what circumstances could it be refused when the business model is unsuitable?"
    )
    assert q12.version_date == date(2016, 4, 8)
    assert doc.get("q-tr-1").paragraphs[0].text == "Both counterparties."
    assert doc.get("q-tr-1").heading.startswith("Q&A TR 1.")


def test_old_cesr_style_question_answer_lines() -> None:
    doc = parse_md_qa(OLD, "old", "Old")
    assert [u.unit_id for u in doc.units] == ["q-1", "q-2", "q-3"]
    q2 = doc.get("q-2")
    assert "Can a client proceed after a warning?" in (q2.title or "")
    assert q2.version_date == date(2008, 4, 15)
    assert q2.paragraphs[0].text == "It is for the firm to decide."


def test_fallback_to_sections_without_markers() -> None:
    doc = parse_md_qa(NO_MARKERS, "cd", "Commodity derivatives")
    assert [u.kind for u in doc.units] == [UnitKind.GUIDELINE, UnitKind.GUIDELINE]
    assert doc.units[0].heading == "1. Position limits"
    assert doc.units[1].paragraphs[1].text == "They may apply for an exemption."


def test_manifest_scopes_and_local_files() -> None:
    manifest = load_manifest(ROOT / "data" / "manifest.yaml")
    core = {s.id for s in manifest.sources if s.index_scope is IndexScope.CORE}
    assert {"esma-qa-cfds-speculative", "dr-2017-565-en", "mifid2-en"} <= core
    assert "esma-qa-emir" not in core
    for src in manifest.sources:
        if src.local_path:
            assert (ROOT / src.local_path).exists(), src.local_path


@pytest.mark.parametrize(
    ("name", "minimum"),
    [("esma35-36-794_qa_on_cfds_and_other_speculative_products_mifid.md", 19),
     ("esma35-36-1262_technical_qas_product_intervention.md", 13),
     ("esma70-145-111_qa_on_mar.md", 40),
     ("esma70-1861941480-52_qa_on_emir_implementation.md", 100)],
)  # fmt: skip
def test_real_sources(name: str, minimum: int) -> None:
    path = ROOT / "sources" / name
    if not path.exists():
        pytest.skip("source not in checkout")
    doc = parse_md_qa(path.read_text(encoding="utf-8"), "x", "x")
    qa = [u for u in doc.units if u.kind is UnitKind.QA]
    assert len(qa) >= minimum
    assert len({u.unit_id for u in doc.units}) == len(doc.units)
    assert all(u.paragraphs for u in qa)
