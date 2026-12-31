"""Golden-set label validation against consolidated texts."""

from pathlib import Path

import pytest

from mifid_compass.eval.schema import GoldenItem, GoldenSet, RelevantUnit
from mifid_compass.eval.validate_labels import (
    Versions,
    compare_label,
    load_versions,
    main,
    similarity,
    validate,
)
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph, UnitKind

ROOT = Path(__file__).resolve().parents[1]


def unit(unit_id: str, paragraphs: list[tuple[str, str]], notes: list[str] | None = None,
         title: str = "T") -> LegalUnit:  # fmt: skip
    return LegalUnit(unit_id=unit_id, kind=UnitKind.ARTICLE, number=unit_id[4:], title=title,
                     heading=f"Article {unit_id[4:]}", amendment_notes=notes or [],
                     paragraphs=[Paragraph(text=t, ref=r) for r, t in paragraphs])  # fmt: skip


def doc(units: list[LegalUnit]) -> LegalDocument:
    return LegalDocument(doc_id="d", title="D", layer=Layer.LEVEL_1, language="en", units=units)


SAME = "Member States shall require investment firms to act honestly fairly and professionally"
OLD = doc([
    unit("art-24", [("1", SAME), ("2", "the old second paragraph")]),
    unit("art-27", [("1", SAME), ("3", "execution venues shall publish quality reports yearly"),
                    ("6", "RTS on the content of the reports")]),
    unit("art-50", [("1", "synchronisation of business clocks")], title="Clocks"),
])  # fmt: skip
NEW = doc([
    unit("art-24", [("1", SAME), ("2", "the old second paragraph")]),
    unit("art-27", [("1", SAME), ("3", "no remuneration for routing client orders")],
         notes=["deleted after 1", "paragraph 6 not in the consolidated text (deleted)"]),
    unit("art-16a", [(None, "exemption")]),  # type: ignore[list-item]
])  # fmt: skip
V = Versions(original=OLD, consolidated=NEW)


def item(uid: str, labels: list[tuple[str, str | None]]) -> GoldenItem:
    return GoldenItem(id=f"esma:{uid}", question="q", question_lang="en", reference_answer="a",
                      source_doc="esma", source_unit=uid, section="1", reviewed=True,
                      relevant=[RelevantUnit(act="mifid2", unit_id=u, paragraph=p)
                                for u, p in labels])  # fmt: skip


def test_similarity_is_on_words() -> None:
    assert similarity("Article 25(2), of MiFID", "article 25 2 of mifid") == 1.0
    assert similarity("a b c d", "w x y z") == 0.0


def test_unchanged_labels_pass() -> None:
    assert compare_label(V, "art-24", None, 0.85) is None
    assert compare_label(V, "art-24", "2", 0.85) is None
    assert compare_label(V, "art-27", "1", 0.85) is None
    assert compare_label(V, "art-16a", None, 0.85) is None  # inserted: nothing to compare


def test_missing_unit_paragraph_and_change() -> None:
    status, detail = compare_label(V, "art-50", None, 0.85)  # type: ignore[misc]
    assert status == "MISSING" and "'Clocks'" in detail
    status, detail = compare_label(V, "art-27", "6", 0.85)  # type: ignore[misc]
    assert status == "PARAGRAPH-MISSING" and "paragraph 6 not in the consolidated text" in detail
    status, detail = compare_label(V, "art-27", "3", 0.85)  # type: ignore[misc]
    assert status == "CHANGED" and detail.startswith("similarity 0.")


def test_validate_groups_items_per_label_and_sorts_by_severity() -> None:
    golden = GoldenSet(seed="s", items=[
        item("q-1", [("art-27", "3"), ("art-24", None)]),
        item("q-2", [("art-27", "3"), ("art-50", None), ("art-27", "6")]),
    ])  # fmt: skip
    findings = validate(golden, {"mifid2": V})
    assert [(f.status, f.label, f.items) for f in findings] == [
        ("MISSING", "mifid2:art-50", ["esma:q-2"]),
        ("PARAGRAPH-MISSING", "mifid2:art-27(6)", ["esma:q-2"]),
        ("CHANGED", "mifid2:art-27(3)", ["esma:q-1", "esma:q-2"]),
    ]
    line = findings[2].line()
    assert "mifid2:art-27(3)" in line and line.endswith("2 item(s): esma:q-1, esma:q-2")
    assert "\n" not in line
    assert validate(golden, {}) == []  # acts without a consolidated text are not checked


def test_on_the_repo_sources(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    if not (ROOT / "sources" / "original" / "L_2014173EN.01034901.md").exists():
        pytest.skip("sources not in checkout")
    versions = load_versions(ROOT / "data/manifest.yaml", ROOT / "configs/eval.yaml", ROOT)
    assert set(versions) == {"mifid2", "mifir", "dr-2017-565", "dd-2017-593"}
    mifid = versions["mifid2"]
    assert mifid.consolidated.get("art-16a") and not any(
        u.unit_id == "art-16a" for u in mifid.original.units
    )
    monkeypatch.chdir(ROOT)
    assert main([]) == 0
    out = capsys.readouterr().out
    # DD 2017/593 art 13(8) is no longer in the consolidated text (still labelled: the
    # metrics are per article)
    assert "PARAGRAPH-MISSING dd-2017-593:art-13(8)" in out
    # the labels on MiFID II art 27(3) and 27(6), rewritten and deleted by Directive (EU)
    # 2024/790, were removed from the golden set (ADR 0005)
    assert "mifid2:art-27(" not in out
    assert "labels on consolidated acts" in out
