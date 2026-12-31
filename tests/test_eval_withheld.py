"""Golden items whose text is withheld from the repository and read from the document."""

import logging
from pathlib import Path

import pytest

from mifid_compass.eval.golden import load_golden, write_golden
from mifid_compass.eval.schema import GoldenItem, GoldenSet, RelevantUnit
from mifid_compass.eval.withheld import WithheldTextError, load_full_golden, restore, withhold
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph


def item(doc: str, question: str, answer: str) -> GoldenItem:
    return GoldenItem(id=f"{doc}:q-1.1", question=question, question_lang="es",
                      reference_answer=answer, source_doc=doc, source_unit="q-1.1", section="1",
                      relevant=[RelevantUnit(act="mifid2", unit_id="art-25")], reviewed=True,
                      notes="note")  # fmt: skip


def document(answer: str = "Sí. \n\nCon límites.") -> LegalDocument:
    return LegalDocument(doc_id="cnmv", title="C", layer=Layer.LEVEL_3_QA, language="es", units=[
        LegalUnit(unit_id="q-1.1", kind="qa", heading="P&R 1.1", title="¿Se puede?",
                  number="1.1", paragraphs=[Paragraph(number=str(n), text=t) for n, t in
                                            enumerate(answer.split("\n\n"))])])  # fmt: skip


GOLDEN = GoldenSet(seed="s", items=[item("esma", "Q?", "A."),
                                    item("cnmv", "¿Se puede?", "Sí.\n\nCon límites.")])  # fmt: skip


def test_withhold_removes_only_the_text() -> None:
    esma, cnmv = withhold(GOLDEN, ["cnmv"]).items
    assert esma == GOLDEN.items[0]
    assert (cnmv.question, cnmv.reference_answer) == ("", "")
    assert cnmv.text_sha256 is not None
    assert cnmv.relevant == GOLDEN.items[1].relevant and cnmv.notes == "note"


def test_restore_gives_back_the_same_golden_set(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert restore(withhold(GOLDEN, ["cnmv"]), {"cnmv": document()}) == GOLDEN
    assert not caplog.records


def test_restore_warns_if_the_publisher_changed_the_answer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    changed = restore(withhold(GOLDEN, ["cnmv"]), {"cnmv": document("No.")})
    assert changed.items[1].reference_answer == "No."
    assert "cnmv:q-1.1" in caplog.text


def test_load_full_golden_needs_the_document(tmp_path: Path) -> None:
    path, processed = tmp_path / "golden.yaml", tmp_path / "processed"
    processed.mkdir()
    write_golden(GOLDEN, path)
    assert "text_sha256" not in path.read_text(encoding="utf-8")
    assert load_full_golden(path, processed) == GOLDEN

    write_golden(withhold(GOLDEN, ["cnmv"]), path)
    assert "¿Se puede?" not in path.read_text(encoding="utf-8")
    assert load_golden(path) == withhold(GOLDEN, ["cnmv"])
    with pytest.raises(WithheldTextError, match=r"ingest\.download"):
        load_full_golden(path, processed)
    (processed / "cnmv.json").write_text(document().model_dump_json(), encoding="utf-8")
    assert load_full_golden(path, processed) == GOLDEN
