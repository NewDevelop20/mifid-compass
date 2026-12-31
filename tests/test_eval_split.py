from pathlib import Path

import pytest
import yaml

from mifid_compass.config import Settings
from mifid_compass.eval.config import EvalConfig, load_eval_config
from mifid_compass.eval.holdout import load_holdout
from mifid_compass.eval.split import (
    compute_holdout,
    main,
    quota,
    sections,
    split_document,
    write_holdout,
)
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph, UnitKind

ROOT = Path(__file__).resolve().parents[1]


def qa(number: str) -> LegalUnit:
    return LegalUnit(
        unit_id=f"q-{number}",
        kind=UnitKind.QA,
        number=number,
        heading=f"Q&A {number}. Question?",
        title="Question?",
        paragraphs=[Paragraph(text="Answer.")],
    )


def make_doc(
    doc_id: str, sizes: dict[int, int], extra: list[LegalUnit] | None = None
) -> LegalDocument:
    """A Q&A document with `sizes[section]` questions per section."""
    units = [qa(f"{s}.{i}") for s, n in sizes.items() for i in range(1, n + 1)]
    return LegalDocument(doc_id=doc_id, title=doc_id, layer=Layer.LEVEL_3_QA, language="en",
                         units=units + (extra or []))  # fmt: skip


def make_cfg(**overrides: object) -> EvalConfig:
    data: dict[str, object] = {
        "seed": "test-seed",
        "holdout_fraction": 0.25,
        "min_per_section": 1,
        "holdout_sources": ["esma", "cnmv"],
        "holdout_path": "eval/golden/holdout.yaml",
        "golden_path": "eval/golden/golden.yaml",
        "out_of_scope_path": "eval/golden/out_of_scope.yaml",
        "reports_dir": "eval/reports",
        "k_values": [1, 3, 5, 10, 20],
        "retrieve_depth": 50,
        "acts": {"mifid2": {"doc_ids": ["mifid2-en", "mifid2-es"], "aliases": ["MiFID II"]}},
    }
    data.update(overrides)
    return EvalConfig.model_validate(data)


DOCS = {
    "esma": make_doc("esma", {1: 25, 2: 10, 3: 4, 4: 2, 5: 1}),
    "cnmv": make_doc("cnmv", {2: 8, 3: 15}),
}


# --- quota and determinism --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("n", "expected"),
    [(1, 0), (2, 1), (3, 1), (4, 1), (6, 2), (10, 3), (25, 6), (35, 9)],
)
def test_quota_rounds_half_up_with_minimum(n: int, expected: int) -> None:
    assert quota(n, 0.25, 1) == expected


def test_split_is_deterministic_and_seed_dependent() -> None:
    cfg = make_cfg()
    first, second = compute_holdout(DOCS, cfg), compute_holdout(DOCS, cfg)
    assert first == second
    other = compute_holdout(DOCS, make_cfg(seed="another-seed"))
    assert other.units != first.units
    # same sizes per section whatever the seed: the quota is exact
    assert {k: len(v) for k, v in other.units.items()} == {
        k: len(v) for k, v in first.units.items()
    }


def test_quota_per_section_is_exact() -> None:
    held = compute_holdout(DOCS, make_cfg()).units["esma"]
    per_section = {s: sum(1 for u in held if u.startswith(f"q-{s}.")) for s in "12345"}
    assert per_section == {"1": 6, "2": 3, "3": 1, "4": 1, "5": 0}


# --- stability --------------------------------------------------------------------------------


@pytest.mark.parametrize("n", range(1, 30))
def test_adding_a_qa_moves_at_most_one_existing_item(n: int) -> None:
    cfg = make_cfg()
    before = set(split_document(make_doc("esma", {1: n}), cfg))
    after = set(split_document(make_doc("esma", {1: n + 1}), cfg))
    newcomer = f"q-1.{n + 1}"
    moved = (before ^ after) - {newcomer}
    assert len(moved) <= 1


def test_other_sections_are_untouched_when_one_grows() -> None:
    cfg = make_cfg()
    before = split_document(make_doc("esma", {1: 10, 2: 7}), cfg)
    after = split_document(make_doc("esma", {1: 10, 2: 8}), cfg)
    assert [u for u in before if u.startswith("q-1.")] == [u for u in after if u.startswith("q-1.")]


# --- minimum per section and non-Q&A units ----------------------------------------------------


def test_minimum_per_section() -> None:
    cfg = make_cfg(holdout_fraction=0.1, min_per_section=1)
    held = split_document(make_doc("esma", {1: 2, 2: 3, 3: 1}), cfg)
    assert sum(u.startswith("q-1.") for u in held) == 1  # floor(0.2 + 0.5) = 0 -> minimum 1
    assert sum(u.startswith("q-2.") for u in held) == 1
    assert not any(u.startswith("q-3.") for u in held)  # single-Q&A sections are never held out


def test_non_qa_units_are_ignored() -> None:
    article = LegalUnit(unit_id="art-1", kind=UnitKind.ARTICLE, number="1", heading="Article 1",
                        paragraphs=[Paragraph(text="x")])  # fmt: skip
    section = LegalUnit(unit_id="s-001", kind=UnitKind.GUIDELINE, heading="Intro",
                        paragraphs=[Paragraph(text="x")])  # fmt: skip
    with_extra = make_doc("esma", {1: 8}, extra=[article, section])
    cfg = make_cfg()
    held = split_document(with_extra, cfg)
    assert held == split_document(make_doc("esma", {1: 8}), cfg)
    assert all(u.startswith("q-") for u in held)


def test_missing_source_is_reported() -> None:
    with pytest.raises(ValueError, match="not parsed"):
        compute_holdout({"esma": DOCS["esma"]}, make_cfg())


# --- CLI: the split is frozen once written ----------------------------------------------------


def _cli_setup(tmp_path: Path) -> tuple[Path, Path]:
    processed = tmp_path / "processed"
    processed.mkdir()
    for doc_id, doc in DOCS.items():
        (processed / f"{doc_id}.json").write_text(doc.model_dump_json(), encoding="utf-8")
    cfg = make_cfg(holdout_path=str(tmp_path / "golden" / "holdout.yaml"))
    config_path = tmp_path / "eval.yaml"
    config_path.write_text(yaml.safe_dump(cfg.model_dump(mode="json")), encoding="utf-8")
    return config_path, processed


def test_cli_writes_then_refuses_to_overwrite_without_force(tmp_path: Path) -> None:
    config_path, processed = _cli_setup(tmp_path)
    args = ["--config", str(config_path), "--processed-dir", str(processed)]
    assert main(args) == 0
    holdout_path = tmp_path / "golden" / "holdout.yaml"
    frozen = load_holdout(holdout_path)
    assert frozen == compute_holdout(DOCS, make_cfg())
    assert main(args) == 0  # unchanged corpus: up to date

    # the corpus changes (a parser fix adds Q&As): the frozen split is kept...
    grown = make_doc("esma", {1: 26, 2: 10, 3: 4, 4: 2, 5: 1})
    (processed / "esma.json").write_text(grown.model_dump_json(), encoding="utf-8")
    assert main(args) == 1
    assert load_holdout(holdout_path) == frozen
    # ...unless regeneration is explicitly requested
    assert main([*args, "--force"]) == 0
    regenerated = load_holdout(holdout_path)
    assert regenerated != frozen

    # `excluded_only` is reviewed by hand: a forced regeneration keeps it
    assert regenerated is not None
    kept = next(u for u in sections(grown)["1"] if not regenerated.contains("esma", u))
    write_holdout(regenerated.model_copy(update={"excluded_only": {"esma": [kept]}}), holdout_path)
    (processed / "esma.json").write_text(DOCS["esma"].model_dump_json(), encoding="utf-8")
    assert main([*args, "--force"]) == 0
    again = load_holdout(holdout_path)
    assert again is not None and again.excluded_only == {"esma": [kept]}


# --- configuration ----------------------------------------------------------------------------


def test_repo_eval_config_and_act_lookup() -> None:
    cfg = load_eval_config(ROOT / "configs" / "eval.yaml")
    assert cfg.seed == "mifid-compass-golden-v1"
    assert cfg.holdout_sources == ["esma-qa-investor-protection", "cnmv-faq-mifid2-es"]
    assert cfg.act_of("mifid2-es") == "mifid2"
    assert cfg.act_of("dr-2017-565-en") == "dr-2017-565"
    assert cfg.act_of("esma-suitability-guidelines") == "esma-suitability-guidelines"
    assert "Reglamento Delegado (UE) 2017/565" in cfg.acts["dr-2017-565"].aliases


def test_config_validation() -> None:
    with pytest.raises(ValueError, match="retrieve_depth"):
        make_cfg(retrieve_depth=10)
    with pytest.raises(ValueError, match="belongs to acts"):
        make_cfg(acts={"a": {"doc_ids": ["x"]}, "b": {"doc_ids": ["x"]}})


def test_docstore_for_collection() -> None:
    s = Settings(docstore_path=Path("data/index/docstore.sqlite"), qdrant_collection="main")
    assert s.docstore_for("main") == Path("data/index/docstore.sqlite")
    assert s.docstore_for("ablation-fixed") == Path("data/index/docstore.ablation-fixed.sqlite")
    assert s.processed_dir == Path("data/processed")
