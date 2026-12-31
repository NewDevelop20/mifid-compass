"""Typed HTTP client of the API (used by the Streamlit UI, usable from notebooks)."""

import httpx

from mifid_compass.api.schemas import AskRequest, AskResponse, HealthResponse
from mifid_compass.generation.schema import GeneratedAnswer

LAYER_LABELS = {
    "level_1": "Nivel 1 · Ley",
    "level_2": "Nivel 2 · Actos delegados",
    "level_3_guidelines": "Nivel 3 · Directrices ESMA",
    "level_3_qa": "Nivel 3 · Q&A",
    "national": "Nacional",
}
CONFIDENCE_LABELS = {"high": "alta", "medium": "media", "low": "baja"}


class ApiError(RuntimeError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


def _detail(response: httpx.Response) -> str:
    try:
        return str(response.json().get("detail", response.text))
    except ValueError:
        return response.text


class ApiClient:
    def __init__(
        self, base_url: str, timeout_s: float = 300.0, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._client = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout_s,
                                    transport=transport)  # fmt: skip

    def health(self) -> HealthResponse:
        response = self._client.get("/health")
        if response.status_code not in (200, 503):
            raise ApiError(response.status_code, _detail(response))
        return HealthResponse.model_validate(response.json())

    def ask(self, question: str, k: int | None = None) -> AskResponse:
        body = AskRequest(question=question, k=k).model_dump(exclude_none=True)
        response = self._client.post("/ask", json=body)
        if response.is_error:
            raise ApiError(response.status_code, _detail(response))
        return AskResponse.model_validate(response.json())


def layer_label(layer: str) -> str:
    return LAYER_LABELS.get(layer, layer)


def status_line(result: GeneratedAnswer) -> str:
    """One line under the answer: answered/abstained, confidence, model and prompt."""
    status = "Abstención" if result.abstained else "Respuesta"
    confidence = CONFIDENCE_LABELS.get(result.confidence.value, result.confidence.value)
    return f"{status} · confianza {confidence} · {result.model} · {result.prompt_version}"


def usage_line(response: AskResponse) -> str:
    t, u = response.timings, response.usage
    parts = [f"{t.total_ms / 1000:.1f} s (retrieval {t.retrieval_ms / 1000:.1f} s, "
             f"LLM {t.generation_ms / 1000:.1f} s)"]  # fmt: skip
    if u.prompt_tokens is not None:
        parts.append(f"{u.prompt_tokens:,} + {u.completion_tokens or 0:,} tokens")
    if u.cost is not None:
        parts.append(f"{u.cost:.4f} {u.currency}")
    return " · ".join(parts)
