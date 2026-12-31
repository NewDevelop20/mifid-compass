"""Structured output: what the LLM must return and what the generator returns."""

from enum import StrEnum
from typing import Self

from pydantic import BaseModel, Field, model_validator


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @property
    def rank(self) -> int:
        return {"low": 0, "medium": 1, "high": 2}[self.value]

    def cap(self, ceiling: "Confidence") -> "Confidence":
        return self if self.rank <= ceiling.rank else ceiling


class LLMCitation(BaseModel):
    source: str  # "S3"
    quote: str = ""  # short verbatim passage that supports the claim, in its own language


class LLMAnswer(BaseModel):
    """The JSON object the prompt asks for."""

    answer: str
    citations: list[LLMCitation] = Field(default_factory=list)
    confidence: Confidence = Confidence.LOW
    abstained: bool = False


class LLMStatement(BaseModel):
    text: str = Field(min_length=1)
    sources: list[str] = Field(default_factory=list)  # ["S3", "S4"]


class LLMStatements(BaseModel):
    """What ``answer-v3`` and ``answer-v4`` ask for: sentences with their sources."""

    statements: list[LLMStatement]
    confidence: Confidence = Confidence.LOW
    abstained: bool = False

    @model_validator(mode="after")
    def _only_an_abstention_is_empty(self) -> Self:
        if not self.statements and not self.abstained:
            raise ValueError("an answer needs at least one statement")
        return self


class Citation(BaseModel):
    """A resolved citation: the source id the LLM used, mapped to the corpus unit."""

    source_id: str  # "S3"
    doc_id: str
    unit_id: str
    citation: str  # canonical, from chunking: "Art. 25.2", "¶19", "Q&A 2.5"
    title: str  # act / document name: "MiFID II", "Directrices ESMA idoneidad"
    layer: str
    language: str
    quote: str = ""

    @property
    def label(self) -> str:
        return f"{self.title}, {self.citation}"


class GeneratedAnswer(BaseModel):
    question: str
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    confidence: Confidence = Confidence.LOW
    abstained: bool = False
    # "no_context" | "llm" | "no_valid_citations" | "out_of_scope"
    abstention_reason: str | None = None
    invalid_citations: list[str] = Field(default_factory=list)  # ids not in the context
    warnings: list[str] = Field(default_factory=list)
    prompt_version: str
    model: str
    source_count: int = 0
