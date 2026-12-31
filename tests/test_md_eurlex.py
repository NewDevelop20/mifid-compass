from datetime import date
from pathlib import Path

import pytest

from mifid_compass.chunking.structural import ChunkRole, chunk_document
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.md_eurlex import parse_eurlex_md
from mifid_compass.ingest.schema import HierarchyLevel, UnitKind

SOURCES = Path(__file__).resolve().parents[1] / "sources" / "original"

SAMPLE_EN = """<!-- Source: https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:32014L0065 -->

| 12.6.2014 | EN | Official Journal of the European Union | L 173/349 |
| --- | --- | --- | --- |

---

# DIRECTIVE 2014/65/EU OF THE EUROPEAN PARLIAMENT AND OF THE COUNCIL

THE EUROPEAN PARLIAMENT AND THE COUNCIL OF THE EUROPEAN UNION,

Having regard to the opinion of the European Central Bank (1),

Whereas:

(1) Directive 2004/39/EC has been substantially amended.

(2) Investors should be **protected**.

HAVE ADOPTED THIS DIRECTIVE:

## TITLE II

## **AUTHORISATION AND OPERATING CONDITIONS**

## *CHAPTER II*

## ***Operating conditions for investment firms***

## Section 2

## **Provisions to ensure investor protection**

### Article 25

### Assessment of suitability

1. Member States shall require investment firms to act.

2. When providing investment advice the firm shall obtain:

(a) the client's knowledge;

(b) the client's financial situation, including:

(i) ability to bear losses;

(ii) risk tolerance.

Member States shall ensure that bundled packages are suitable.

### Article 26

**Obligations when providing services through another firm**

An investment firm receiving an instruction shall be able to rely on information.

| Column A | Column B |
| --- | --- |
| cell 1 | cell 2 |

### Article 27

**Amendments to Directive 2011/61/EU**

Directive 2011/61/EU is amended as follows:

(a) the following article is inserted:

## ‘ *CHAPTER IIIA*

### Article 4

‘Article 4 shall apply to AIFMs.’.

(b) paragraph 2 is deleted.

*The President*

M. SCHULZ

---

(1) [OJ C 161, 7.6.2012, p. 3](https://eur-lex.europa.eu/legal-content/EN/AUTO/?uri=OJ:C:2012:161:TOC).

---

# ANNEX II

**PROFESSIONAL CLIENTS**

Professional client is a client who possesses the experience.

---

# ANNEX IV

**Correlation table**

| Directive 2004/39/EC | Directive 2014/65/EU |
| --- | --- |
| Article 1 | Article 1 |
| Article 2 | Article 2 |
"""


@pytest.fixture(scope="module")
def doc():  # type: ignore[no-untyped-def]
    return parse_eurlex_md(SAMPLE_EN, "mifid2-en", "MiFID II", Layer.LEVEL_1, "en")


def test_metadata_and_units(doc) -> None:  # type: ignore[no-untyped-def]
    assert doc.version_date == date(2014, 6, 12)
    assert doc.source_url.endswith("CELEX:32014L0065")
    assert [u.unit_id for u in doc.units] == [
        "rec-1",
        "rec-2",
        "art-25",
        "art-26",
        "art-27",
        "annex-ii",
    ]  # fmt: skip  (correlation-table annex and footnotes dropped)
    assert doc.get("rec-2").paragraphs[0].text == "Investors should be protected."


def test_article_heading_and_hierarchy(doc) -> None:  # type: ignore[no-untyped-def]
    art = doc.get("art-25")
    assert art.heading == "Article 25. Assessment of suitability"
    assert [(h.level, h.label, h.title) for h in art.hierarchy] == [
        (HierarchyLevel.TITLE, "TITLE II", "AUTHORISATION AND OPERATING CONDITIONS"),
        (HierarchyLevel.CHAPTER, "CHAPTER II", "Operating conditions for investment firms"),
        (HierarchyLevel.SECTION, "Section 2", "Provisions to ensure investor protection"),
    ]
    assert doc.get("art-26").title == "Obligations when providing services through another firm"


def test_paragraph_refs(doc) -> None:  # type: ignore[no-untyped-def]
    refs = [p.ref for p in doc.get("art-25").paragraphs]
    assert refs == ["1", "2", "2.a", "2.b", "2.b.i", "2.b.ii", "2.b.ii"]


def test_tables_and_quoted_amendments(doc) -> None:  # type: ignore[no-untyped-def]
    assert doc.get("art-26").paragraphs[-1].text == "cell 1 | cell 2"
    art27 = doc.get("art-27")
    quoted = [p.text for p in art27.paragraphs if p.quoted]
    assert quoted[0].startswith("‘ CHAPTER IIIA") and "Article 4" in quoted[1]
    assert art27.paragraphs[-1].text == "(b) paragraph 2 is deleted."
    assert art27.paragraphs[-1].ref == "b"


def test_spanish_points_without_opening_parenthesis() -> None:
    md = SAMPLE_EN.replace("(a) the client's", "a) the client's").replace(
        "(i) ability", "i) ability"
    )
    doc = parse_eurlex_md(md, "x", "x", Layer.LEVEL_1, "es")
    assert [p.ref for p in doc.get("art-25").paragraphs][:5] == ["1", "2", "2.a", "2.b", "2.b.i"]


def test_letter_i_after_h_is_a_letter() -> None:
    items = "\n\n".join(f"({c}) item {c};" for c in "abcdefghij")
    md = SAMPLE_EN.replace("(a) the client's knowledge;", items)
    refs = [
        p.ref for p in parse_eurlex_md(md, "x", "x", Layer.LEVEL_1, "en").get("art-25").paragraphs
    ]
    assert refs[2:12] == [f"2.{c}" for c in "abcdefghij"]


def test_chunk_citations_in_english(doc) -> None:  # type: ignore[no-untyped-def]
    cites = {c.citation for c in chunk_document(doc) if c.role is ChunkRole.PARENT}
    assert {"Recital 1", "Art. 25", "Annex II"} <= cites


@pytest.mark.parametrize(
    ("name", "articles", "recitals"),
    [("L_2014173EN.01034901.md", 97, 170), ("L_2014173ES.01034901.md", 97, 170),
     ("L_2014173EN.01008401.md", 55, 55), ("L_2017087EN.01050001.md", 16, 34)],
)  # fmt: skip
def test_real_sources(name: str, articles: int, recitals: int) -> None:
    path = SOURCES / name
    if not path.exists():
        pytest.skip("source not in checkout")
    doc = parse_eurlex_md(path.read_text(encoding="utf-8"), "x", "x", Layer.LEVEL_1, "en")
    arts = [u for u in doc.units if u.kind is UnitKind.ARTICLE]
    assert [u.number for u in arts] == [str(n) for n in range(1, articles + 1)]
    assert len([u for u in doc.units if u.kind is UnitKind.RECITAL]) == recitals
