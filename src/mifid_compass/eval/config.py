"""Typed model of `configs/eval.yaml`."""

from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from mifid_compass.references import Act

__all__ = ["Act", "EvalConfig", "load_eval_config"]


class OverrideTarget(BaseModel):
    act: str
    unit_id: str
    paragraph: str | None = None


class ReferenceOverride(BaseModel):
    """Manual resolution of one citation of one golden item (see configs/eval.yaml)."""

    item: str  # golden item id, "<doc_id>:<unit_id>"
    citation: str  # the unresolved citation text, as extracted
    resolve_to: list[OverrideTarget] = Field(min_length=1)
    reason: str


class CrossLeakage(BaseModel):
    """Detection of indexed Q&As that reproduce held-out ones (see eval.cross_leakage)."""

    target_doc: str = "esma-qa-investor-protection"  # the held-out Q&As
    candidate_doc: str = "cnmv-faq-mifid2-es"  # the indexed Q&As that may copy them
    # cosine similarity (bge-m3 dense) of the whole Q&As and of their best paragraph pair
    similarity_threshold: float = Field(default=0.80, gt=0, le=1)
    paragraph_threshold: float = Field(default=0.85, gt=0, le=1)
    min_paragraph_words: int = Field(default=15, ge=1)  # shorter paragraphs are not compared


class Bootstrap(BaseModel):
    """Percentile bootstrap over golden items (confidence intervals, paired comparison)."""

    resamples: int = Field(default=1000, ge=100)
    seed: int = 20260
    confidence: float = Field(default=0.95, gt=0, lt=1)


class EvalConfig(BaseModel):
    seed: str = Field(min_length=1)
    holdout_fraction: float = Field(gt=0, lt=1)
    min_per_section: int = Field(ge=0)
    holdout_sources: list[str] = Field(min_length=1)

    holdout_path: Path
    golden_path: Path
    golden_split_path: Path = Path("eval/golden/golden_split.yaml")
    out_of_scope_path: Path
    reports_dir: Path

    k_values: list[int] = Field(min_length=1)
    retrieve_depth: int = Field(gt=0)

    acts: dict[str, Act] = Field(default_factory=dict)
    reference_overrides: list[ReferenceOverride] = Field(default_factory=list)
    cross_leakage: CrossLeakage = Field(default_factory=CrossLeakage)
    # dev/test split of the golden set (ADR 0006): share of each (source, section) in test
    test_fraction: float = Field(default=1 / 3, gt=0, lt=1)
    bootstrap: Bootstrap = Field(default_factory=Bootstrap)

    @field_validator("k_values")
    @classmethod
    def _sorted_positive_k(cls, ks: list[int]) -> list[int]:
        if any(k <= 0 for k in ks):
            raise ValueError("k_values must be positive")
        return sorted(set(ks))

    @model_validator(mode="after")
    def _check(self) -> "EvalConfig":
        if self.retrieve_depth < max(self.k_values):
            raise ValueError("retrieve_depth must be >= max(k_values)")
        seen: dict[str, str] = {}
        for act, spec in self.acts.items():
            for doc_id in spec.doc_ids:
                if doc_id in seen:
                    raise ValueError(
                        f"doc_id {doc_id!r} belongs to acts {seen[doc_id]!r} and {act!r}"
                    )
                seen[doc_id] = act
        for ov in self.reference_overrides:
            unknown = {t.act for t in ov.resolve_to} - set(self.acts)
            if unknown:
                raise ValueError(f"override for {ov.item!r} targets unknown acts {sorted(unknown)}")
        return self

    def act_of(self, doc_id: str) -> str:
        """Act a document belongs to; the doc_id itself if it belongs to none."""
        for act, spec in self.acts.items():
            if doc_id in spec.doc_ids:
                return act
        return doc_id


def load_eval_config(path: Path) -> EvalConfig:
    with path.open(encoding="utf-8") as f:
        return EvalConfig.model_validate(yaml.safe_load(f))
