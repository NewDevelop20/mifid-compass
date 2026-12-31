"""Cross leakage detection: CNMV Q&As that reproduce or cite held-out ESMA Q&As."""

from mifid_compass.eval.config import CrossLeakage
from mifid_compass.eval.cross_leakage import Reference, detect, find_references, render
from mifid_compass.eval.schema import Holdout
from mifid_compass.index.embedder import HashingEmbedder
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph, UnitKind

# sections and numbers that exist in the ESMA document
NUMBERS = {3: {12, 13}, 7: {1, 6, 9, 10}, 8: {11}, 9: set(range(1, 36)), 15: {1}}


def targets(text: str) -> list[str]:
    return [r.target for r in find_references(text, NUMBERS)]


def test_references_written_as_in_the_cnmv_faq() -> None:
    # CNMV q-11.5: two numbers, section named after them
    assert targets(
        "Véanse las Q&A 24 (ESMA_QA_1836) y 31 (ESMA_QA_1844) de ESMA, sección de "
        "información de costes y gastos."
    ) == ["q-9.24", "q-9.31"]
    # CNMV q-4.4: "Q&A de ESMA 1 (...) y 10 (...)", research inducements (section 7, not 12)
    assert targets(
        "Lo tratan las Q&A de ESMA 1 (ESMA_QA_1789) y 10 (ESMA_QA_1798), apartado "
        "“Inducements (research)”"
    ) == ["q-7.1", "q-7.10"]
    # CNMV q-15.2: explicit "Sección 3"
    assert targets("lo explica la Q&A 13 de ESMA (ESMA_QA_1779), Sección 3 Recording") == ["q-3.13"]
    # CNMV q-13.4: "Información ex post" is the post-sale reporting section
    assert targets("lo dice la Q&A 11 de ESMA (ESMA_QA_1811), sección Información ex post") == [
        "q-8.11"
    ]
    # dotted numbers carry the section
    assert targets("véase la pregunta 3.12 de las Q&A de ESMA") == ["q-3.12"]


def test_ambiguous_and_non_esma_references() -> None:
    refs = find_references("la pregunta 1 (ESMA_QA_1842) de este documento de ESMA", NUMBERS)
    assert {r.target for r in refs} == {"q-7.1", "q-9.1", "q-15.1"}
    assert all(r.ambiguous for r in refs)
    assert find_references("la pregunta 24 de la CNMV sobre costes", NUMBERS) == []
    # numbers that do not exist in the named section are not references to it
    assert targets("la Q&A 99 de ESMA sobre costes y gastos") == []


def qa(uid: str, title: str, answer: str) -> LegalUnit:
    return LegalUnit(unit_id=uid, kind=UnitKind.QA, number=uid[2:], heading=title, title=title,
                     paragraphs=[Paragraph(text=answer)])  # fmt: skip


ESMA = LegalDocument(doc_id="esma", title="E", layer=Layer.LEVEL_3_QA, language="en", units=[
    qa("q-9.24", "ex ante costs discretionary portfolio management",
       "both service costs and financial instrument costs should be aggregated ex ante "
       "for discretionary portfolio management clients every year"),
    qa("q-9.25", "indexed question", "something unrelated about telephone recording"),
    qa("q-3.13", "recording advice", "article 16 7 only requires recording of client orders"),
])  # fmt: skip
CNMV = LegalDocument(doc_id="cnmv", title="C", layer=Layer.LEVEL_3_QA, language="es", units=[
    # near copy of q-9.24 (same words: the hashing embedder is bag-of-words)
    qa("q-11.1", "costes ex ante", "both service costs and financial instrument costs should "
       "be aggregated ex ante for discretionary portfolio management clients every year"),
    # cites q-3.13 explicitly
    qa("q-15.2", "grabación", "se ha tratado en la Q&A 13 de ESMA de la Sección 3 Recording"),
    qa("q-15.9", "otra", "texto distinto sin relación alguna con nada"),
    # held out itself: never a candidate
    qa("q-11.2", "costes ex ante", "both service costs and financial instrument costs should "
       "be aggregated ex ante for discretionary portfolio management clients every year"),
])  # fmt: skip
HOLDOUT = Holdout(seed="s", fraction=0.25,
                  units={"esma": ["q-9.24", "q-3.13"], "cnmv": ["q-11.2"]})  # fmt: skip
CFG = CrossLeakage(target_doc="esma", candidate_doc="cnmv", similarity_threshold=0.9,
                   paragraph_threshold=0.9, min_paragraph_words=3)  # fmt: skip


def test_detect_both_signals_and_skip_excluded_units() -> None:
    det = detect(ESMA, CNMV, HOLDOUT, HashingEmbedder(dim=512), CFG)
    pairs = {(c.target, c.candidate): c for c in det.candidates}
    assert set(pairs) == {("q-9.24", "q-11.1"), ("q-3.13", "q-15.2")}
    assert pairs[("q-9.24", "q-11.1")].signals == "similarity"
    assert pairs[("q-9.24", "q-11.1")].paragraph_score > 0.99
    assert pairs[("q-3.13", "q-15.2")].signals == "reference"
    assert det.candidates[0].candidate == "q-15.2"  # explicit references first
    assert [(t, c) for t, c, _ in det.calibration] == [("q-3.13", "q-15.2")]
    assert all(c != "q-11.2" for _, c, _, _ in det.near_misses)

    # a unit already in excluded_only is not a candidate any more
    grouped = HOLDOUT.model_copy(update={"excluded_only": {"cnmv": ["q-11.1"]}})
    det2 = detect(ESMA, CNMV, grouped, HashingEmbedder(dim=512), CFG)
    assert {c.candidate for c in det2.candidates} == {"q-15.2"}

    report = render(det, CFG, HOLDOUT)
    assert "| 1 | q-3.13 | q-15.2 | reference |" in report
    assert "## Near misses" in report and "Q&A 13 de ESMA" in report


def test_reference_is_hashable_for_deduplication() -> None:
    r = Reference("q-1.1", "x")
    assert len({r, Reference("q-1.1", "x")}) == 1
