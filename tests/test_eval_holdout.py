from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from mifid_compass.chunking.structural import ChunkingConfig
from mifid_compass.eval.holdout import apply_holdout, load_holdout
from mifid_compass.eval.retrieval import find_leaked_units
from mifid_compass.eval.schema import Holdout
from mifid_compass.index import store
from mifid_compass.index.build import Chunker, build_index
from mifid_compass.index.docstore import DocStore
from mifid_compass.index.embedder import HashingEmbedder
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument, LegalUnit, Paragraph, UnitKind

QA_IDS = [f"q-1.{i}" for i in range(1, 7)] + [f"q-2.{i}" for i in range(1, 4)]
HELD = ["q-1.2", "q-1.5", "q-2.3"]


def marker(unit_id: str) -> str:
    """Unique token in each answer, to detect leaked text in any chunk."""
    return "marker" + unit_id.replace("q-", "").replace(".", "x")


def qa_doc() -> LegalDocument:
    units = [
        LegalUnit(
            unit_id=uid,
            kind=UnitKind.QA,
            number=uid.removeprefix("q-"),
            heading=f"Q&A {uid}. What does the firm need to assess?",
            title="What does the firm need to assess?",
            paragraphs=[
                Paragraph(text=f"The firm must assess the client profile {marker(uid)}."),
                Paragraph(text=f"It must also keep records of the assessment {marker(uid)}."),
            ],
        )
        for uid in QA_IDS
    ]
    return LegalDocument(
        doc_id="qa", title="Q&As", layer=Layer.LEVEL_3_QA, language="en", units=units
    )


def law_doc() -> LegalDocument:
    unit = LegalUnit(
        unit_id="art-25", kind=UnitKind.ARTICLE, number="25", heading="Article 25",
        paragraphs=[Paragraph(text="1. Firms shall assess suitability.", ref="1", label="1")],
    )  # fmt: skip
    return LegalDocument(
        doc_id="law", title="Law", layer=Layer.LEVEL_1, language="en", units=[unit]
    )


HOLDOUT = Holdout(seed="s", fraction=0.25, units={"qa": HELD, "absent-doc": ["q-9.9"]})


# --- apply_holdout ------------------------------------------------------------------------------


def test_apply_holdout_removes_exactly_the_held_out_units() -> None:
    qa, law = qa_doc(), law_doc()
    out_qa, out_law = apply_holdout([qa, law], HOLDOUT)
    assert [u.unit_id for u in out_qa.units] == [u for u in QA_IDS if u not in HELD]
    assert out_law == law  # documents without held-out units are unchanged


def test_apply_holdout_does_not_modify_the_originals() -> None:
    qa = qa_doc()
    before = qa.model_dump()
    (out,) = apply_holdout([qa], HOLDOUT)
    assert qa.model_dump() == before
    assert [u.unit_id for u in qa.units] == QA_IDS
    assert out is not qa and out.units is not qa.units


def test_apply_holdout_without_split_keeps_everything() -> None:
    qa = qa_doc()
    (out,) = apply_holdout([qa], None)
    assert out == qa and out is not qa


def test_excluded_only_units_are_removed_from_documents_and_index() -> None:
    """Q&As that reproduce a held-out one (ADR 0005) leave the index like the held-out ones."""
    holdout = HOLDOUT.model_copy(update={"excluded_only": {"qa": ["q-1.1"]}})
    gone = {*HELD, "q-1.1"}
    (out,) = apply_holdout([qa_doc()], holdout)
    assert [u.unit_id for u in out.units] == [u for u in QA_IDS if u not in gone]

    client = store.connect(None, ":memory:")
    docstore = DocStore(":memory:")
    cfg = ChunkingConfig(max_tokens=60, min_tokens=5)
    build_index([qa_doc()], HashingEmbedder(), client, docstore, "c", cfg, holdout=HOLDOUT)
    # an index built before the exclusion does not pass the guard...
    assert find_leaked_units(client, "c", holdout) == ["qa:q-1.1"]
    # ...until it is rebuilt
    build_index([qa_doc()], HashingEmbedder(), client, docstore, "c", cfg, holdout=holdout)
    assert find_leaked_units(client, "c", holdout) == []


def test_repo_holdout_excludes_the_confirmed_cross_leakage() -> None:
    holdout = load_holdout(Path(__file__).parents[1] / "eval" / "golden" / "holdout.yaml")
    assert holdout is not None
    assert holdout.excluded_only == {
        "cnmv-faq-mifid2-es": ["q-11.5", "q-11.7", "q-11.14", "q-11.18", "q-12.4", "q-15.2"]
    }


def test_load_holdout_missing_file(tmp_path: Path) -> None:
    assert load_holdout(tmp_path / "nope.yaml") is None


# --- build: no held-out unit reaches the index -------------------------------------------------


def _indexed_texts(client: QdrantClient, collection: str) -> list[dict[str, object]]:
    points, _ = client.scroll(collection, limit=10_000, with_payload=True, with_vectors=False)
    return [dict(p.payload or {}) for p in points]


@pytest.mark.parametrize("chunker", ["structural", "fixed"])
def test_build_never_indexes_held_out_units(chunker: Chunker) -> None:
    client = store.connect(None, ":memory:")
    docstore = DocStore(":memory:")
    # small budget: several children / windows per document
    cfg = ChunkingConfig(max_tokens=60, min_tokens=5)
    stats = build_index([qa_doc(), law_doc()], HashingEmbedder(), client, docstore, "c", cfg,
                        holdout=HOLDOUT, chunker=chunker)  # fmt: skip
    assert stats.excluded_units == len(HELD)

    payloads = _indexed_texts(client, "c")
    assert payloads, "nothing indexed"
    texts = " ".join(str(p["text"]) for p in payloads)
    stored = " ".join(row[0] for row in docstore._db.execute("SELECT body FROM chunks"))
    for uid in HELD:
        assert marker(uid) not in texts  # no text of a held-out Q&A in Qdrant...
        assert marker(uid) not in stored  # ...nor in the docstore
    assert not {(p["doc_id"], p["unit_id"]) for p in payloads} & {("qa", u) for u in HELD}
    # everything else is still indexed
    for uid in QA_IDS:
        if uid not in HELD:
            assert marker(uid) in texts


def test_rebuild_with_holdout_removes_previously_indexed_units() -> None:
    """An index built without the split loses the held-out units on the next build."""
    client = store.connect(None, ":memory:")
    docstore = DocStore(":memory:")
    cfg = ChunkingConfig(max_tokens=60, min_tokens=5)
    build_index([qa_doc()], HashingEmbedder(), client, docstore, "c", cfg)  # e.g. --no-holdout
    assert any(marker("q-1.2") in str(p["text"]) for p in _indexed_texts(client, "c"))

    stats = build_index([qa_doc()], HashingEmbedder(), client, docstore, "c", cfg, holdout=HOLDOUT)
    assert stats.deleted > 0 and stats.embedded == 0
    assert not any(marker("q-1.2") in str(p["text"]) for p in _indexed_texts(client, "c"))
