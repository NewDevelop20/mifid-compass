"""Generation settings, loaded from configs/generation.yaml (defaults when it is missing)."""

from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator


class ContextMode(StrEnum):
    CHILDREN = "children"  # the retrieved children of each unit (precise, short)
    PARENTS = "parents"  # the whole parent unit (more context, more tokens)


class ContextConfig(BaseModel):
    mode: ContextMode = ContextMode.CHILDREN
    max_sources: int = Field(default=10, gt=0)  # units (sources) shown to the LLM
    max_tokens: int = Field(default=8000, gt=0)  # approx. tokens of source text in total
    # children mode: use the tokens left over to complete the numbered paragraphs of which
    # only one piece was retrieved, if the whole paragraph is not longer than the maximum
    complete_paragraphs: bool = False
    max_paragraph_tokens: int = Field(default=2000, gt=0)


class GenerationConfig(BaseModel):
    # chunks asked to the retrieval; a unit can bring several, so k >> max_sources
    k: int = Field(default=50, gt=0)
    context: ContextConfig = Field(default_factory=ContextConfig)
    prompt_version: str = "answer-v1"  # a key of generation.prompts.PROMPTS
    json_mode: bool = True  # ask the provider for a JSON object
    repair_attempts: int = Field(default=1, ge=0)  # extra turns when the JSON is invalid
    abstention_message: str = (
        "No encuentro en las fuentes indexadas información suficiente para responder "
        "con citas a esta pregunta."
    )

    # scope filter on the cited provisions (ADR 0014); None = off
    scope_config: Path | None = None

    @field_validator("prompt_version")
    @classmethod
    def _known_prompt(cls, v: str) -> str:
        from mifid_compass.generation.prompts import PROMPTS

        if v not in PROMPTS:
            raise ValueError(f"unknown prompt_version {v!r}; known: {sorted(PROMPTS)}")
        return v


def load_generation_config(path: Path | None) -> GenerationConfig:
    if path is None or not path.exists():
        return GenerationConfig()
    with path.open(encoding="utf-8") as f:
        return GenerationConfig.model_validate(yaml.safe_load(f) or {})
