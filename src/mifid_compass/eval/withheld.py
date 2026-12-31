"""Golden questions whose text cannot be redistributed (ADR 0020).

The CNMV publishes its Q&As without a reuse licence, so the public copy of the repository
keeps the labels of those golden items but not their question and answer. The evaluation
commands read both from the parsed document, which `ingest.download` and `ingest.parse`
obtain from the publisher.
"""

import hashlib
import logging
from collections.abc import Collection, Mapping
from pathlib import Path

from mifid_compass.config import get_settings
from mifid_compass.eval.golden import clean, load_docs, load_golden, qa_text
from mifid_compass.eval.schema import GoldenItem, GoldenSet
from mifid_compass.ingest.schema import LegalDocument

log = logging.getLogger(__name__)


class WithheldTextError(ValueError):
    """The text of a withheld golden item is not available."""


def text_hash(question: str, answer: str) -> str:
    return hashlib.sha256(f"{question}\n\n{answer}".encode()).hexdigest()


def withhold(golden: GoldenSet, doc_ids: Collection[str]) -> GoldenSet:
    """Remove the text of the items that come from `doc_ids`; keep its hash."""

    def strip(item: GoldenItem) -> GoldenItem:
        if item.source_doc not in doc_ids or item.text_sha256 is not None:
            return item
        return item.model_copy(update={
            "question": "", "question_es": None, "reference_answer": "",
            "text_sha256": text_hash(item.question, item.reference_answer),
        })  # fmt: skip

    return golden.model_copy(update={"items": [strip(i) for i in golden.items]})


def restore(golden: GoldenSet, docs: Mapping[str, LegalDocument]) -> GoldenSet:
    """Fill the withheld items from the parsed documents; the other items do not change."""
    units = {(d.doc_id, u.unit_id): u for d in docs.values() for u in d.units}
    items, changed = [], []
    for item in golden.items:
        if item.text_sha256 is None:
            items.append(item)
            continue
        unit = units.get((item.source_doc, item.source_unit))
        if unit is None:
            raise WithheldTextError(
                f"{item.id}: its text is not in the repository and {item.source_doc} is not "
                "parsed or no longer has it: run ingest.download and ingest.parse first"
            )
        question, answer = (clean(t) for t in qa_text(unit))
        if text_hash(question, answer) != item.text_sha256:
            changed.append(item.id)
        items.append(item.model_copy(update={
            "question": question, "reference_answer": answer, "text_sha256": None,
        }))  # fmt: skip
    if changed:
        log.warning("the publisher changed %d golden questions since they were labelled; their "
                    "results are not comparable: %s", len(changed), ", ".join(changed))  # fmt: skip
    return golden.model_copy(update={"items": items})


def load_full_golden(path: Path, processed_dir: Path | None = None) -> GoldenSet | None:
    """The golden set with every text, for the commands that ask the questions."""
    golden = load_golden(path)
    if golden is None:
        return None
    withheld = {i.source_doc for i in golden.items if i.text_sha256 is not None}
    if not withheld:
        return golden
    return restore(golden, load_docs(processed_dir or get_settings().processed_dir, withheld))
