"""Data models of the evaluation artefacts in `eval/golden/`."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class Holdout(BaseModel):
    """Q&As held out of the evaluation index (and used as golden questions)."""

    seed: str
    fraction: float
    units: dict[str, list[str]]  # doc_id -> held-out unit_ids (the golden questions)
    # Group holdout (ADR 0005): units kept out of the evaluation index because they
    # reproduce a held-out one (CNMV answers copying ESMA Q&As), but not exam questions.
    excluded_only: dict[str, list[str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _disjoint(self) -> "Holdout":
        both = sorted(
            f"{doc}:{u}"
            for doc, ids in self.excluded_only.items()
            for u in ids
            if u in self.units.get(doc, [])
        )
        if both:
            raise ValueError(f"units both held out and excluded_only: {both}")
        return self

    def contains(self, doc_id: str, unit_id: str) -> bool:
        """Held out as a golden question."""
        return unit_id in self.units.get(doc_id, [])

    def excludes(self, doc_id: str, unit_id: str) -> bool:
        """Kept out of the evaluation index: held out or excluded_only."""
        return self.contains(doc_id, unit_id) or unit_id in self.excluded_only.get(doc_id, [])

    def excluded_units(self) -> dict[str, list[str]]:
        """doc_id -> every unit kept out of the evaluation index."""
        out = {doc: list(ids) for doc, ids in self.units.items()}
        for doc, ids in self.excluded_only.items():
            out.setdefault(doc, []).extend(ids)
        return out


class RelevantUnit(BaseModel):
    """A unit that answers (part of) a golden question."""

    act: str  # act key from configs/eval.yaml (or a doc_id for documents outside any act)
    unit_id: str  # e.g. "art-25"
    paragraph: str | None = None  # e.g. "2" for Article 25(2)
    source: Literal["auto", "manual"] = "auto"


class GoldenItem(BaseModel):
    id: str  # e.g. "esma-qa-investor-protection:q-2.5"
    question: str
    question_lang: str  # "en" | "es"
    question_es: str | None = None  # Spanish rendering of an English question
    reference_answer: str
    source_doc: str
    source_unit: str
    section: str
    relevant: list[RelevantUnit] = Field(default_factory=list)
    unresolved_refs: list[str] = Field(default_factory=list)  # citations not mapped to units
    reviewed: bool = False
    notes: str | None = None
    # Set when the text of the Q&A is withheld because its publisher does not license it
    # (ADR 0020): `question` and `reference_answer` are then empty and `eval.withheld` reads
    # them from the parsed document. The hash tells whether the publisher changed them.
    text_sha256: str | None = None


class GoldenSet(BaseModel):
    seed: str
    items: list[GoldenItem] = Field(default_factory=list)


class OutOfScopeItem(BaseModel):
    """A question the system should refuse to answer (abstention, Phase 6).

    Not used by the retrieval metrics: there is no relevant unit to retrieve.
    """

    id: str = Field(pattern=r"^oos-[a-z]+-\d{2}$")  # oos-<category>-<nn>
    question: str = Field(min_length=1)
    lang: Literal["es", "en"]
    reason: str = Field(min_length=1)  # why the system must abstain


class OutOfScopeSet(BaseModel):
    items: list[OutOfScopeItem] = Field(min_length=1)

    @field_validator("items")
    @classmethod
    def _unique_ids(cls, items: list[OutOfScopeItem]) -> list[OutOfScopeItem]:
        ids = [i.id for i in items]
        if len(ids) != len(set(ids)):
            raise ValueError(
                f"duplicate out-of-scope ids: {sorted({i for i in ids if ids.count(i) > 1})}"
            )
        return items
