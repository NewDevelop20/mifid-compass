"""Keep held-out Q&As out of every index used for evaluation.

The frozen split (`eval/golden/holdout.yaml`, see `eval.split`) lists, per document, the
Q&A units reserved as golden questions. `apply_holdout` removes them from the parsed
documents *before chunking*, so neither their text nor any window overlapping it can
reach the index - whatever the chunker. The units of `excluded_only` (Q&As that reproduce
a held-out one, ADR 0005) are removed in the same way.
"""

from collections.abc import Sequence
from pathlib import Path

import yaml

from mifid_compass.eval.schema import Holdout
from mifid_compass.ingest.schema import LegalDocument


def load_holdout(path: Path) -> Holdout | None:
    """The frozen split, or None if it has not been generated yet."""
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as f:
        return Holdout.model_validate(yaml.safe_load(f))


def apply_holdout(docs: Sequence[LegalDocument], holdout: Holdout | None) -> list[LegalDocument]:
    """Copies of `docs` without the excluded units (the inputs are left untouched)."""
    excluded = holdout.excluded_units() if holdout else {}
    out = []
    for doc in docs:
        held = set(excluded.get(doc.doc_id, []))
        out.append(
            doc.model_copy(update={"units": [u for u in doc.units if u.unit_id not in held]})
        )
    return out
