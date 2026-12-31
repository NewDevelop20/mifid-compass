"""HTTP API and its client over a fake LLM and an in-memory retriever (no index, no network)."""

from collections.abc import Callable, Iterator, Sequence

import httpx
import pytest
from fastapi.testclient import TestClient

from mifid_compass.api.client import ApiClient, ApiError, layer_label, status_line, usage_line
from mifid_compass.api.main import create_app
from mifid_compass.api.schemas import AskResponse
from mifid_compass.api.service import AskService
from mifid_compass.generation.answer import AnswerGenerator
from mifid_compass.generation.config import GenerationConfig
from mifid_compass.generation.pipeline import MissingCollectionError
from mifid_compass.llm import FakeLLM, Usage
from mifid_compass.observability.config import ObservabilityConfig, Price
from mifid_compass.observability.tracing import MemorySink, TracedLLM, Tracer
from mifid_compass.retrieval.hybrid import Hit
from tests.test_generation import HITS, QUESTION, TITLES, _reply

CFG = ObservabilityConfig(prices={"paid": Price(input_per_mtok=1.0, output_per_mtok=2.0)})


def _service(
    answer: Callable[[str], str] = lambda p: _reply(), hits: Sequence[Hit] = HITS
) -> tuple[AskService, MemorySink, list[int]]:
    sink = MemorySink()
    tracer = Tracer([sink], background=False)
    fake = FakeLLM(answer, usage=Usage(1000, 100))
    fake.name = "openai_compatible:paid"
    llm = TracedLLM(fake, tracer, CFG)
    ks: list[int] = []

    def retriever(question: str, k: int) -> list[Hit]:
        ks.append(k)
        return list(hits)

    generator = AnswerGenerator(llm, GenerationConfig(prompt_version="answer-v2"), retriever,
                                TITLES)  # fmt: skip
    return AskService(generator, retriever, tracer, CFG, "mifid_compass"), sink, ks


@pytest.fixture
def api() -> Iterator[tuple[TestClient, MemorySink, list[int]]]:
    service, sink, ks = _service()
    with TestClient(create_app(lambda: service)) as client:
        yield client, sink, ks


def test_health_reports_model_and_prompt(api: tuple[TestClient, MemorySink, list[int]]) -> None:
    client, _, _ = api
    body = client.get("/health").json()
    assert body == {"status": "ok", "model": "openai_compatible:paid",
                    "prompt_version": "answer-v2", "collection": "mifid_compass",
                    "detail": None}  # fmt: skip


def test_ask_returns_cited_answer_sources_timings_and_usage(
    api: tuple[TestClient, MemorySink, list[int]],
) -> None:
    client, sink, ks = api
    response = client.post("/ask", json={"question": QUESTION})
    assert response.status_code == 200
    body = AskResponse.model_validate(response.json())
    assert not body.result.abstained and [c.source_id for c in body.result.citations] == [
        "S1", "S2"]  # fmt: skip
    # only the cited sources, with the text the LLM saw
    assert [s.source_id for s in body.sources] == ["S1", "S2"]
    assert body.sources[0].title == TITLES["mifid2"] and "necessary information" in body.sources[
        0].text  # fmt: skip
    assert ks == [50]  # generation.yaml default k
    assert body.timings.total_ms >= body.timings.retrieval_ms + body.timings.generation_ms
    assert body.usage.prompt_tokens == 1000 and body.usage.completion_tokens == 100
    assert body.usage.cost == pytest.approx(1.2e-3)
    assert response.headers["X-Trace-Id"] == body.trace_id
    names = [s.name for s in sink.traces[0]]
    assert names == ["ask", "retrieval", "generation", "llm.chat"]
    root = sink.traces[0][0]
    assert root.attributes["input"] == QUESTION and root.attributes["abstained"] is False


def test_k_override_reaches_the_retriever(api: tuple[TestClient, MemorySink, list[int]]) -> None:
    client, _, ks = api
    assert client.post("/ask", json={"question": QUESTION, "k": 20}).status_code == 200
    assert ks == [20]


@pytest.mark.parametrize("body", [{"question": "x"}, {"question": QUESTION, "k": 0}, {}])
def test_invalid_requests_are_rejected(
    api: tuple[TestClient, MemorySink, list[int]], body: dict[str, object]
) -> None:
    assert api[0].post("/ask", json=body).status_code == 422


def test_no_context_abstains_without_calling_the_llm() -> None:
    service, sink, _ = _service(hits=[])
    with TestClient(create_app(lambda: service)) as client:
        body = client.post("/ask", json={"question": QUESTION}).json()
    assert body["result"]["abstained"] and body["sources"] == []
    assert body["usage"]["prompt_tokens"] is None
    assert [s.name for s in sink.traces[0]] == ["ask", "retrieval", "generation"]


def test_unusable_llm_answer_is_a_502_and_is_traced() -> None:
    service, sink, _ = _service(answer=lambda p: "not json")
    with TestClient(create_app(lambda: service)) as client:
        response = client.post("/ask", json={"question": QUESTION})
    assert response.status_code == 502 and "could not be used" in response.json()["detail"]
    assert sink.traces[0][0].error is not None


def test_provider_rate_limit_is_a_503_with_retry_after() -> None:
    def rate_limited(prompt: str) -> str:
        request = httpx.Request("POST", "https://llm/chat/completions")
        raise httpx.HTTPStatusError("429", request=request, response=httpx.Response(
            429, headers={"Retry-After": "30"}, request=request))  # fmt: skip

    service, _, _ = _service(answer=rate_limited)
    with TestClient(create_app(lambda: service)) as client:
        response = client.post("/ask", json={"question": QUESTION})
    assert response.status_code == 503 and response.headers["Retry-After"] == "30"


def test_missing_index_keeps_the_api_up_but_unavailable() -> None:
    def factory() -> AskService:
        raise MissingCollectionError("collection 'mifid_compass' does not exist")

    with TestClient(create_app(factory)) as client:
        health = client.get("/health")
        ask = client.post("/ask", json={"question": QUESTION})
    assert health.status_code == 503 and "does not exist" in health.json()["detail"]
    assert ask.status_code == 503


def test_client_against_the_app(api: tuple[TestClient, MemorySink, list[int]]) -> None:
    client, _, _ = api
    transport = httpx.MockTransport(lambda r: _forward(client, r))
    api_client = ApiClient("http://api", transport=transport)
    assert api_client.health().status == "ok"
    response = api_client.ask(QUESTION, k=30)
    assert response.result.citations
    assert status_line(response.result).startswith("Respuesta · confianza")
    assert "tokens" in usage_line(response) and "USD" in usage_line(response)
    down = ApiClient("http://api", transport=httpx.MockTransport(
        lambda r: httpx.Response(503, json={"detail": "rate limit"})))  # fmt: skip
    with pytest.raises(ApiError) as e:
        down.ask(QUESTION)
    assert e.value.status_code == 503 and e.value.detail == "rate limit"


def _forward(client: TestClient, request: httpx.Request) -> httpx.Response:
    response = client.request(request.method, request.url.path, content=request.content,
                              headers={"content-type": "application/json"})  # fmt: skip
    return httpx.Response(response.status_code, content=response.content,
                          headers=response.headers)  # fmt: skip


def test_layer_labels() -> None:
    assert layer_label("level_3_qa") == "Nivel 3 · Q&A" and layer_label("other") == "other"
