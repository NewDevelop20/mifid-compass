import re
from datetime import date
from pathlib import Path

import pytest

from mifid_compass.ingest.html_boe import ordinal_to_int, parse_boe_html
from mifid_compass.ingest.schema import HierarchyLevel, LegalDocument, UnitKind

FIXTURE = Path(__file__).parent / "fixtures" / "boe_sample.html"
REAL_LAW = Path(__file__).resolve().parents[1] / "data" / "raw" / "ley-6-2023-es.html"


@pytest.fixture(scope="module")
def doc() -> LegalDocument:
    return parse_boe_html(FIXTURE.read_bytes(), doc_id="ley-test")


def test_document_metadata(doc: LegalDocument) -> None:
    assert doc.title == "Ley 1/2099, de 1 de enero, de Prueba"
    assert doc.version_date == date(2026, 10, 7)
    assert [u.unit_id for u in doc.units] == [
        "preamble-I", "preamble-II", "art-1", "art-1-bis", "art-2", "da-1", "dd-1", "df-13",
    ]  # fmt: skip


def test_paragraph_refs_follow_legal_numbering(doc: LegalDocument) -> None:
    art = doc.get("art-1")
    assert [(p.label, p.ref) for p in art.paragraphs] == [
        ("1", "1"), (None, "1"), ("a", "1.a"), ("1.º", "1.a.1.º"), ("b", "1.b"), ("2", "2"),
    ]  # fmt: skip


def test_inline_links_are_kept_and_text_is_clean(doc: LegalDocument) -> None:
    first = doc.get("art-1").paragraphs[0]
    assert first.text == "1. Esta ley regula el texto refundido, de prueba."
    assert first.links[0].href == "https://www.boe.es/buscar/act.php?id=BOE-A-2010-10544"


def test_notes_and_ui_are_not_paragraphs(doc: LegalDocument) -> None:
    art = doc.get("art-1")
    assert art.amendment_notes == ["Se modifica por el art. 10 de la Ley Orgánica 2/2024."]
    assert not any("Subir" in p.text or "Seleccionar" in p.text for p in art.paragraphs)


def test_hierarchy(doc: LegalDocument) -> None:
    levels = [(h.level, h.label, h.title) for h in doc.get("art-1-bis").hierarchy]
    assert levels == [
        (HierarchyLevel.TITLE, "TÍTULO I", "Disposiciones generales"),
        (HierarchyLevel.CHAPTER, "CAPÍTULO I", "Objeto"),
        (HierarchyLevel.SECTION, "Sección 1.ª", "Idoneidad"),
    ]
    # A new chapter closes the previous chapter and its sections.
    assert [h.label for h in doc.get("art-2").hierarchy] == ["TÍTULO I", "CAPÍTULO II"]
    assert doc.get("da-1").hierarchy == []


def test_tables_are_flattened(doc: LegalDocument) -> None:
    assert doc.get("art-1-bis").paragraphs[1].text == "Concepto | Importe\nComisión | 1 %"


def test_provisions_and_quoted_text(doc: LegalDocument) -> None:
    df = doc.get("df-13")
    assert df.kind is UnitKind.FINAL_PROVISION
    assert df.title == "Modificación de otra ley"
    assert [p.quoted for p in df.paragraphs] == [False, True, True]
    # Quoted articles of other acts never become units of this act.
    assert "art-5" not in {u.unit_id for u in doc.units}


@pytest.mark.parametrize(
    ("word", "expected"),
    [("primera", 1), ("única", 1), ("décima", 10), ("undécima", 11),
     ("decimotercera", 13), ("decimoséptima", 17), ("vigésima", 20),
     ("vigésima primera", 21), ("xyz", None)],
)  # fmt: skip
def test_ordinal_to_int(word: str, expected: int | None) -> None:
    assert ordinal_to_int(word) == expected


@pytest.mark.skipif(not REAL_LAW.exists(), reason="run the downloader to fetch Ley 6/2023")
def test_real_ley_6_2023() -> None:
    doc = parse_boe_html(REAL_LAW.read_bytes(), doc_id="ley-6-2023-es")
    articles = [u for u in doc.units if u.kind is UnitKind.ARTICLE]
    numbers = {int(re.match(r"\d+", u.number or "").group()) for u in articles}  # type: ignore[union-attr]
    assert numbers == set(range(1, max(numbers) + 1))
    assert len({u.unit_id for u in doc.units}) == len(doc.units)
    assert all(u.paragraphs for u in doc.units)
    suitability = doc.get("art-204")
    assert suitability.title == "Evaluación de la idoneidad"
    assert suitability.hierarchy[0].label == "TÍTULO VIII"
