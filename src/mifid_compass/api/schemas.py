"""Request and response models of the HTTP API (the contract the UI and clients use)."""

from pydantic import BaseModel, Field

from mifid_compass.generation.schema import GeneratedAnswer


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    # chunks asked to the retrieval; default: `k` in configs/generation.yaml
    k: int | None = Field(default=None, ge=1, le=100)


class SourceText(BaseModel):
    """A source cited by the answer, with the text the LLM saw (for the UI expanders)."""

    source_id: str  # "S3"
    title: str
    citation: str
    layer: str
    language: str
    text: str


class UsageOut(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost: float | None = None  # None: model without a price in configs/observability.yaml
    currency: str = "USD"


class Timings(BaseModel):
    total_ms: float
    retrieval_ms: float
    generation_ms: float


class AskResponse(BaseModel):
    result: GeneratedAnswer
    sources: list[SourceText] = Field(default_factory=list)
    timings: Timings
    usage: UsageOut = Field(default_factory=UsageOut)
    trace_id: str | None = None


class HealthResponse(BaseModel):
    status: str  # "ok" | "unavailable"
    model: str | None = None
    prompt_version: str | None = None
    collection: str | None = None
    detail: str | None = None
