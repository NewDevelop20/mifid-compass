from pathlib import Path

import pytest
import yaml

from mifid_compass.eval.config import EvalConfig
from mifid_compass.eval.golden import build_golden, load_golden, main, merge, stats, write_golden
from mifid_compass.eval.schema import GoldenSet, Holdout, RelevantUnit
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph, UnitKind


def unit(unit_id: str, kind: UnitKind = UnitKind.ARTICLE, title: str | None = None,
         paragraphs: tuple[str, ...] = ("Text.",)) -> LegalUnit:  # fmt: skip
    return LegalUnit(
        unit_id=unit_id, kind=kind, number=unit_id.split("-", 1)[1], heading=unit_id, title=title,
        paragraphs=[Paragraph(text=t) for t in paragraphs],
    )  # fmt: skip


def doc(doc_id: str, layer: Layer, lang: str, units: list[LegalUnit]) -> LegalDocument:
    return LegalDocument(doc_id=doc_id, title=doc_id, layer=layer, language=lang, units=units)


# Real wording from ESMA35-43-349 Q&A 6.2 and 7.4, CNMV P&R 3.10
QA = doc("esma-qa", Layer.LEVEL_3_QA, "en", [
    unit("q-6.2", UnitKind.QA,
         title="Article 38(1)(d) of the MiFID II Delegated Regulation states that investment firms "
               "shall inform the issuer client. Are investment firms required to provide details "
               "of each individual investor client?",
         paragraphs=("Information on targeted investors should be provided at least by per type of "
                     "client. This is consistent with Article 40(5), which states that, during the "
                     "placing process, investment firms shall involve the issuer client.",)),
    unit("q-7.4", UnitKind.QA, title="Can investment firms accept research from third country providers?",
         paragraphs=("EU/EEA firms subject to MiFID II inducements rules must comply with these "
                     "requirements (Article 24, paragraphs (7), (8) and (9), and the relevant level "
                     "two provisions).", "See also Article 16a of MiFID II and Article 3(3) of RTS 28.")),
    unit("q-9.9", UnitKind.QA, title="Is there a question without citations?", paragraphs=("Yes.",)),
    unit("q-9.10", UnitKind.QA, title="Not held out?", paragraphs=("Article 25 of MiFID II.",)),
])  # fmt: skip
CNMV = doc("cnmv-faq", Layer.LEVEL_3_QA, "es", [
    unit("q-3.10", UnitKind.QA, title="¿Puede una plataforma recibir incentivos?",
         paragraphs=("Se refiere el artículo 11.2 de la Directiva Delegada. No obstante, la entidad "
                     "debe cumplir el artículo 24.9 de MiFID II.",)),
])  # fmt: skip
MIFID = doc("mifid2-en", Layer.LEVEL_1, "en", [unit("art-24"), unit("art-25")])
DR = doc("dr-2017-565-en", Layer.LEVEL_2, "en", [unit("art-38"), unit("art-40")])
DD = doc("dd-2017-593-en", Layer.LEVEL_2, "en", [unit("art-11")])
DOCS = {d.doc_id: d for d in (QA, CNMV, MIFID, DR, DD)}

HOLDOUT = Holdout(
    seed="s", fraction=0.25, units={"esma-qa": ["q-6.2", "q-7.4", "q-9.9"], "cnmv-faq": ["q-3.10"]}
)


def make_cfg(tmp_path: Path | None = None, overrides: bool = True) -> EvalConfig:
    base = tmp_path or Path("eval")
    data: dict[str, object] = {
        "seed": "s", "holdout_fraction": 0.25, "min_per_section": 1,
        "holdout_sources": ["esma-qa", "cnmv-faq"],
        "holdout_path": str(base / "holdout.yaml"), "golden_path": str(base / "golden.yaml"),
        "out_of_scope_path": str(base / "oos.yaml"), "reports_dir": str(base / "reports"),
        "k_values": [1, 5], "retrieve_depth": 10,
        "acts": {
            "mifid2": {"doc_ids": ["mifid2-en"], "aliases": ["MiFID II"]},
            "dr-2017-565": {"doc_ids": ["dr-2017-565-en"],
                            "aliases": ["MiFID II Delegated Regulation", "Delegated Regulation"]},
            "dd-2017-593": {"doc_ids": ["dd-2017-593-en"], "aliases": ["Directiva Delegada"]},
        },
        "reference_overrides": [
            {"item": "esma-qa:q-6.2", "citation": "Article 40(5)",
             "resolve_to": [{"act": "dr-2017-565", "unit_id": "art-40", "paragraph": "5"}], "reason": "r"},
            {"item": "esma-qa:q-7.4", "citation": "Article 24, paragraphs (7), (8) and (9)",
             "resolve_to": [{"act": "mifid2", "unit_id": "art-24", "paragraph": p} for p in "789"],
             "reason": "r"},
            {"item": "esma-qa:q-9.9", "citation": "Article 1", "reason": "never matches",
             "resolve_to": [{"act": "mifid2", "unit_id": "art-1"}]},
        ] if overrides else [],
    }  # fmt: skip
    return EvalConfig.model_validate(data)


def by_id(golden: GoldenSet) -> dict[str, object]:
    return {i.id: i for i in golden.items}


# --- building ---------------------------------------------------------------------------------


def test_items_are_built_from_held_out_qas_only() -> None:
    golden, _ = build_golden(make_cfg(overrides=False), HOLDOUT, DOCS)
    assert [i.id for i in golden.items] == [
        "esma-qa:q-6.2",
        "esma-qa:q-7.4",
        "esma-qa:q-9.9",
        "cnmv-faq:q-3.10",
    ]
    item = golden.items[0]
    assert item.question.startswith("Article 38(1)(d) of the MiFID II Delegated Regulation")
    assert item.reference_answer.startswith("Information on targeted investors")
    assert (item.question_lang, item.section, item.source_doc, item.source_unit) == (
        "en",
        "6",
        "esma-qa",
        "q-6.2",
    )
    assert golden.items[3].question_lang == "es"


def test_references_from_question_and_answer_are_validated() -> None:
    golden, _ = build_golden(make_cfg(overrides=False), HOLDOUT, DOCS)
    items = {i.id: i for i in golden.items}
    q62 = items["esma-qa:q-6.2"]
    assert [(r.act, r.unit_id, r.paragraph, r.source) for r in q62.relevant] == [
        ("dr-2017-565", "art-38", "1.d", "auto")
    ]  # from the question
    assert q62.unresolved_refs == ["Article 40(5)"]  # bare citation in the answer
    q74 = items["esma-qa:q-7.4"]
    # art-16a is cited with its act but does not exist in the parsed (original 2014) text
    assert "Article 16a of MiFID II [mifid2:art-16a not in corpus]" in q74.unresolved_refs
    assert "Article 3(3) of RTS 28" in q74.unresolved_refs
    q310 = items["cnmv-faq:q-3.10"]
    assert {(r.act, r.unit_id, r.paragraph) for r in q310.relevant} == {
        ("dd-2017-593", "art-11", "2"), ("mifid2", "art-24", "9"),
    }  # fmt: skip
    assert items["esma-qa:q-9.9"].relevant == [] and items["esma-qa:q-9.9"].unresolved_refs == []


def test_reference_overrides_resolve_only_their_citation() -> None:
    golden, unused = build_golden(make_cfg(), HOLDOUT, DOCS)
    items = {i.id: i for i in golden.items}
    q62, q74 = items["esma-qa:q-6.2"], items["esma-qa:q-7.4"]
    assert ("dr-2017-565", "art-40", "5", "manual") in {
        (r.act, r.unit_id, r.paragraph, r.source) for r in q62.relevant
    }
    assert "Article 40(5)" not in q62.unresolved_refs
    assert [(r.unit_id, r.paragraph, r.source) for r in q74.relevant] == [
        ("art-24", "7", "manual"), ("art-24", "8", "manual"), ("art-24", "9", "manual"),
    ]  # fmt: skip
    assert "Article 3(3) of RTS 28" in q74.unresolved_refs  # untouched
    assert [o.citation for o in unused] == ["Article 1"]  # reported, not silently ignored


def test_unknown_held_out_unit_is_an_error() -> None:
    bad = Holdout(seed="s", fraction=0.25, units={"esma-qa": ["q-99.1"]})
    with pytest.raises(ValueError, match="not found"):
        build_golden(make_cfg(), bad, DOCS)


# --- merge: reviewed items are never overwritten --------------------------------------------


def test_merge_keeps_reviewed_items_verbatim_and_regenerates_the_rest() -> None:
    generated, _ = build_golden(make_cfg(), HOLDOUT, DOCS)
    existing = generated.model_copy(deep=True)
    reviewed = existing.items[0]
    reviewed.reviewed = True
    reviewed.relevant = [RelevantUnit(act="dr-2017-565", unit_id="art-39", source="manual")]
    reviewed.notes = "checked by hand"
    reviewed.question_es = "¿Deben las empresas dar el detalle de cada inversor?"
    draft = existing.items[1]
    draft.notes = "unreviewed edit"  # not reviewed: will be regenerated
    orphan = generated.items[2].model_copy(update={"id": "esma-qa:q-1.1", "reviewed": True})
    existing.items.append(orphan)

    merged, orphans = merge(existing, generated)
    items = {i.id: i for i in merged.items}
    assert items["esma-qa:q-6.2"] == reviewed  # exactly as reviewed
    assert items["esma-qa:q-7.4"] == generated.items[1]  # regenerated
    assert items["esma-qa:q-7.4"].notes is None
    assert orphans == ["esma-qa:q-1.1"] and "esma-qa:q-1.1" in items  # kept and reported
    assert [i.id for i in merged.items][:4] == [i.id for i in generated.items]  # holdout order


def test_merge_without_existing_file() -> None:
    generated, _ = build_golden(make_cfg(), HOLDOUT, DOCS)
    assert merge(None, generated) == (generated, [])


# --- YAML i/o and CLI ------------------------------------------------------------------------


def test_yaml_uses_block_scalars_and_round_trips(tmp_path: Path) -> None:
    golden, _ = build_golden(make_cfg(), HOLDOUT, DOCS)
    path = tmp_path / "golden.yaml"
    write_golden(golden, path)
    text = path.read_text(encoding="utf-8")
    assert "  question: |-\n    Article 38(1)(d) of the MiFID II Delegated Regulation" in text
    assert "  reference_answer: |-\n" in text
    assert "¿Puede una plataforma" in text  # unicode kept readable
    assert load_golden(path) == golden


def test_cli_regeneration_does_not_overwrite_reviewed_items(tmp_path: Path) -> None:
    processed = tmp_path / "processed"
    processed.mkdir()
    for d in DOCS.values():
        (processed / f"{d.doc_id}.json").write_text(d.model_dump_json(), encoding="utf-8")
    cfg = make_cfg(tmp_path)
    holdout_yaml = yaml.safe_dump(HOLDOUT.model_dump(), sort_keys=False)  # as eval.split writes it
    (tmp_path / "holdout.yaml").write_text(holdout_yaml, encoding="utf-8")
    config_path = tmp_path / "eval.yaml"
    config_path.write_text(yaml.safe_dump(cfg.model_dump(mode="json")), encoding="utf-8")
    args = ["--config", str(config_path), "--processed-dir", str(processed)]

    assert main(args) == 0
    golden = load_golden(cfg.golden_path)
    assert golden is not None and len(golden.items) == 4

    # a reviewer marks one item as reviewed and corrects its labels by hand
    golden.items[0].reviewed = True
    golden.items[0].relevant = [RelevantUnit(act="mifid2", unit_id="art-25", source="manual")]
    write_golden(golden, cfg.golden_path)

    assert main(args) == 0  # regenerate the draft
    again = load_golden(cfg.golden_path)
    assert again is not None
    assert again.items[0] == golden.items[0]
    assert again.items[1:] == build_golden(cfg, HOLDOUT, DOCS)[0].items[1:]


def test_stats() -> None:
    golden, _ = build_golden(make_cfg(), HOLDOUT, DOCS)
    lines = stats(golden)
    assert lines[0].startswith("items: 4")
    assert "items without any relevant reference: 1" in lines
    assert any("RTS 28" in line for line in lines)
