"""EUR-Lex consolidated texts: markers, inserted articles, deletions, recitals from the OJ text.

The fragments below are copied from the consolidated exports in sources/ (MiFID II
02014L0065-20260606 EN/ES, Delegated Regulation 02017R0565-20220802).
"""

from pathlib import Path

import pytest

from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.md_eurlex import consolidated_header, parse_eurlex_md, strip_consolidation
from mifid_compass.ingest.schema import UnitKind

SOURCES = Path(__file__).resolve().parents[1] / "sources"
URL = "https://eur-lex.europa.eu/legal-content/EN/AUTO/?uri=celex:32014L0065"
M8 = "https://eur-lex.europa.eu/legal-content/EN/AUTO/?uri=celex:32021L0338"
M12 = "https://eur-lex.europa.eu/legal-content/EN/AUTO/?uri=celex:32024L0790"

CONSOLIDATED_EN = f"""<!-- Source: https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:02014L0065-20260606 -->
<!-- Title: Consolidated TEXT: 32014L0065 — EN — 06.06.2026 -->

02014L0065 — EN — 06.06.2026 — 014.001

---

This text is meant purely as a documentation tool and has no legal effect.

►B # DIRECTIVE 2014/65/EU OF THE EUROPEAN PARLIAMENT AND OF THE COUNCIL

Amended by:

|  |  | Official Journal |
| --- | --- | --- | --- | --- |
| ►M8 | [DIRECTIVE (EU) 2021/338]({M8}) | L 68 | 14 | 26.2.2021 |

►C1 [Corrigendum, OJ L 188, 13.7.2016, p. 28 (2014/65/EU)]({URL})

---

▼B

# DIRECTIVE 2014/65/EU OF THE EUROPEAN PARLIAMENT AND OF THE COUNCIL

## TITLE I

### SCOPE AND DEFINITIONS

#### Article 4

**Definitions**

1.

For the purposes of this Directive, the following definitions apply:

►C1

(43)

‘structured deposit’ means a deposit as defined in point (3) of Article 2(1) of Directive 2014/49/EU of the European Parliament and of the Council ◄ ( 7 ), which is fully repayable at maturity;

## TITLE II

### AUTHORISATION AND OPERATING CONDITIONS FOR INVESTMENT FIRMS

[▼M8]({M8})

#### Article 16a

**Exemptions from product governance requirements**

An investment firm shall be exempted from the requirements set out in the second to fifth subparagraphs of Article 16(3) and in Article 24(2).

[▼B]({URL})

#### Article 27

**Obligation to execute orders on terms most favourable to the client**

1.

Member States shall require that investment firms take all sufficient steps to obtain the best possible result for their clients.

[▼M12]({M12}) —————

[▼M12]({M12})

3.

Member States shall require that an investment firm shall not receive any remuneration for routing client orders.

5.

►M12

Member States shall require a regulated market to be able to temporarily halt or constrain trading.

◄

#### Article 54

Provision of investment service in an incidental manner

(Article 2(1) of Directive 2014/65/EU)

For the purpose of the exemption in point (c) of Article 2(1), an investment service shall be deemed to be provided in an incidental manner.

---

## ANNEX II

### PROFESSIONAL CLIENTS FOR THE PURPOSE OF THIS DIRECTIVE

Professional client is a client who possesses the experience, knowledge and expertise.

( 7 ) Directive 2014/49/EU of the European Parliament and of the Council of 16 April 2014 on deposit guarantee schemes (OJ L 173, 12.6.2014, p. 149).
"""

CONSOLIDATED_ES = """02014L0065 — ES — 06.06.2026 — 014.002

---

▼B

## TÍTULO II

### CONDICIONES DE AUTORIZACIÓN

#### Artículo 16 bis

**Exenciones de los requisitos en materia de gobernanza de productos**

Las empresas de servicios de inversión quedarán exentas de los requisitos establecidos en el artículo 16, apartado 3.

#### Artículo 29 bis

**Agentes vinculados**

1.

a)

suprimida
"""

ORIGINAL_EN = """| 12.6.2014 | EN | Official Journal of the European Union | L 173/349 |
| --- | --- | --- | --- |

---

# DIRECTIVE 2014/65/EU

Whereas:

(1) Directive 2004/39/EC has been substantially amended.

(2) Investors should be protected.

HAVE ADOPTED THIS DIRECTIVE:

### Article 1

### Scope

1. This Directive shall apply to investment firms.
"""


@pytest.fixture(scope="module")
def doc():  # type: ignore[no-untyped-def]
    return parse_eurlex_md(CONSOLIDATED_EN, "mifid2-en", "MiFID II", Layer.LEVEL_1, "en",
                           recitals_md=ORIGINAL_EN)  # fmt: skip


def test_header_gives_celex_and_consolidation_date() -> None:
    from datetime import date

    assert consolidated_header(CONSOLIDATED_EN) == ("02014L0065", date(2026, 6, 6))
    assert consolidated_header(ORIGINAL_EN) is None


def test_markers_and_footnotes_are_removed(doc) -> None:  # type: ignore[no-untyped-def]
    text = " ".join(p.text for u in doc.units for p in u.paragraphs)
    for marker in ("►", "▼", "◄", "( 7 )", "celex:32021L0338"):
        assert marker not in text
    definition = next(p for p in doc.get("art-4").paragraphs if p.ref == "1.43")
    assert definition.text == (
        "(43) ‘structured deposit’ means a deposit as defined in point (3) of Article 2(1) of "
        "Directive 2014/49/EU of the European Parliament and of the Council, which is fully "
        "repayable at maturity;"
    )
    # the footnote text at the end of the act does not leak into the annex
    assert "deposit guarantee schemes" not in " ".join(
        p.text for p in doc.get("annex-ii").paragraphs
    )


def test_lone_paragraph_labels_are_joined_to_their_text(doc) -> None:  # type: ignore[no-untyped-def]
    art27 = doc.get("art-27")
    assert [p.ref for p in art27.paragraphs] == ["1", "3", "5"]
    assert art27.paragraphs[0].text.startswith(
        "1. Member States shall require that investment firms"
    )
    assert art27.paragraphs[2].text.startswith("5. Member States shall require a regulated market")


def test_inserted_article_gets_a_coherent_unit_id(doc) -> None:  # type: ignore[no-untyped-def]
    art = doc.get("art-16a")
    assert art.number == "16a"
    assert art.heading == "Article 16a. Exemptions from product governance requirements"
    assert [h.label for h in art.hierarchy] == ["TITLE II"]


def test_spanish_bis_maps_to_the_same_unit_id_as_english() -> None:
    es = parse_eurlex_md(CONSOLIDATED_ES, "mifid2-es", "MiFID II", Layer.LEVEL_1, "es")
    assert [u.unit_id for u in es.units] == ["art-16a"]  # art-29a only had a deleted point
    assert (
        es.get("art-16a").title
        == "Exenciones de los requisitos en materia de gobernanza de productos"
    )


def test_deleted_paragraphs_keep_the_numbering_and_are_noted(doc) -> None:  # type: ignore[no-untyped-def]
    art27 = doc.get("art-27")
    assert not any("—" in p.text for p in art27.paragraphs)  # "[▼M12](...) —————"
    assert "deleted after 1" in art27.amendment_notes
    # paragraph 4 vanished without a mark: the gap is recorded too
    assert "paragraph 4 not in the consolidated text (deleted)" in art27.amendment_notes
    # explicit "suprimida" (ES): the point is dropped, its numbering is kept in the note
    es = parse_eurlex_md(CONSOLIDATED_ES + "\n#### Artículo 30\n\n**X**\n\n1.\n\nTexto.\n",
                         "mifid2-es", "MiFID II", Layer.LEVEL_1, "es")  # fmt: skip
    assert "art-29a" not in {u.unit_id for u in es.units}


def test_plain_text_article_title(doc) -> None:  # type: ignore[no-untyped-def]
    art = doc.get("art-54")
    assert art.title == "Provision of investment service in an incidental manner"
    assert art.paragraphs[0].text == "(Article 2(1) of Directive 2014/65/EU)"


def test_recitals_come_from_the_original_act(doc) -> None:  # type: ignore[no-untyped-def]
    recitals = [u for u in doc.units if u.kind is UnitKind.RECITAL]
    assert [u.unit_id for u in recitals] == ["rec-1", "rec-2"]
    assert "art-1" not in {u.unit_id for u in doc.units}  # articles come from the consolidated text
    assert doc.version_date.isoformat() == "2026-06-06"


def test_annex_title_in_a_heading(doc) -> None:  # type: ignore[no-untyped-def]
    annex = doc.get("annex-ii")
    assert annex.heading == "Annex II. PROFESSIONAL CLIENTS FOR THE PURPOSE OF THIS DIRECTIVE"


def test_strip_keeps_text_lines_untouched() -> None:
    assert strip_consolidation("Article 25(2) of MiFID II and point (7).") == (
        "Article 25(2) of MiFID II and point (7)."
    )


# --- the real consolidated exports -----------------------------------------------------------

REAL = [
    ("Consolidated-TEXT-32014L0065-EN-06.06.2026.md", "en", 93, "2026-06-06"),
    ("TEXTO-consolidado-32014L0065-ES-06.06.2026.md", "es", 93, "2026-06-06"),
    ("Consolidated-TEXT-32014R0600-EN-23.11.2025.md", "en", 93, "2025-11-23"),
    ("Consolidated-TEXT-32017R0565-EN-02.08.2022.md", "en", 92, "2022-08-02"),
    ("Consolidated-TEXT-32017L0593-EN-06.06.2026.md", "en", 16, "2026-06-06"),
]


@pytest.mark.parametrize(("name", "lang", "articles", "date"), REAL)
def test_real_consolidated_texts(name: str, lang: str, articles: int, date: str) -> None:
    path = SOURCES / name
    if not path.exists():
        pytest.skip("source not in checkout")
    doc = parse_eurlex_md(path.read_text(encoding="utf-8"), "x", "x", Layer.LEVEL_1, lang)
    arts = [u for u in doc.units if u.kind is UnitKind.ARTICLE]
    assert len(arts) == articles and doc.version_date.isoformat() == date
    assert len({u.unit_id for u in doc.units}) == len(doc.units)
    text = " ".join(p.text for u in doc.units for p in u.paragraphs)
    assert not any(m in text for m in ("►", "▼", "◄", "—————"))


def test_real_mifid2_en_and_es_have_the_same_structure() -> None:
    en_path = SOURCES / "Consolidated-TEXT-32014L0065-EN-06.06.2026.md"
    es_path = SOURCES / "TEXTO-consolidado-32014L0065-ES-06.06.2026.md"
    if not (en_path.exists() and es_path.exists()):
        pytest.skip("sources not in checkout")
    en = parse_eurlex_md(en_path.read_text(encoding="utf-8"), "x", "x", Layer.LEVEL_1, "en")
    es = parse_eurlex_md(es_path.read_text(encoding="utf-8"), "x", "x", Layer.LEVEL_1, "es")
    assert [u.unit_id for u in en.units] == [u.unit_id for u in es.units]
    assert {u.unit_id for u in en.units} >= {
        "art-16a",
        "art-29a",
        "art-51a",
        "art-87a",
        "art-89a",
        "art-95a",
    }
    # same deletions in both; the refs may differ where the exports themselves differ
    # (art 70(3)(a): the ES text still lists point (xxxvii), the EN one does not)
    assert [len(u.amendment_notes) for u in en.units] == [len(u.amendment_notes) for u in es.units]
    same = sum(
        a.amendment_notes == b.amendment_notes for a, b in zip(en.units, es.units, strict=True)
    )
    assert same >= len(en.units) - 2
