"""OpenAI-compatible provider over a mocked HTTP transport (no network, no real key)."""

import json
from collections.abc import Callable

import httpx
import pytest

from mifid_compass.config import Settings
from mifid_compass.llm import LLMEmptyResponseError, OpenAICompatibleLLM, get_llm

Handler = Callable[[httpx.Request], httpx.Response]


def _ok(content: str | None, finish_reason: str = "stop") -> httpx.Response:
    message = {"role": "assistant", "content": content}
    return httpx.Response(200, json={"choices": [{"message": message,
                                                  "finish_reason": finish_reason}]})  # fmt: skip


def _llm(
    handler: Handler, sleeps: list[float] | None = None, **kwargs: float
) -> OpenAICompatibleLLM:
    record = sleeps if sleeps is not None else []
    return OpenAICompatibleLLM(
        "gemini-x", "https://host/v1beta/openai/", "secret-key",
        transport=httpx.MockTransport(handler), sleep=record.append, **kwargs,  # type: ignore[arg-type]
    )  # fmt: skip


def test_posts_a_deterministic_chat_with_bearer_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok("  OK  ")

    llm = _llm(handler, max_tokens=64)
    assert llm.complete("hola", system="sys") == "OK"
    request = seen[0]
    assert str(request.url) == "https://host/v1beta/openai/chat/completions"
    assert request.headers["Authorization"] == "Bearer secret-key"
    body = json.loads(request.content)
    assert body == {"model": "gemini-x", "temperature": 0.0, "max_tokens": 64,
                    "messages": [{"role": "system", "content": "sys"},
                                 {"role": "user", "content": "hola"}]}  # fmt: skip
    assert llm.name == "openai_compatible:gemini-x" and "secret" not in llm.name


@pytest.mark.parametrize("status", [429, 500, 503])
def test_retries_429_and_5xx_with_exponential_backoff(status: int) -> None:
    responses = [httpx.Response(status), httpx.Response(status), _ok("done")]
    sleeps: list[float] = []
    llm = _llm(lambda _: responses.pop(0), sleeps, backoff_base_s=1.5)
    assert llm.complete("q") == "done"
    assert sleeps == [1.5, 3.0]


def test_honours_a_longer_retry_after_header() -> None:
    responses = [httpx.Response(429, headers={"Retry-After": "30"}), _ok("done")]
    sleeps: list[float] = []
    assert _llm(lambda _: responses.pop(0), sleeps, backoff_base_s=1.0).complete("q") == "done"
    assert sleeps == [30.0]


def test_a_daily_quota_retry_after_fails_at_once_instead_of_sleeping() -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429, headers={"Retry-After": "35000.5"})  # ~10 h: per-day limit

    sleeps: list[float] = []
    with pytest.raises(httpx.HTTPStatusError):
        _llm(handler, sleeps, max_retry_after_s=120).complete("q")
    assert calls == [1] and sleeps == []


def test_gives_up_after_max_retries() -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429)

    sleeps: list[float] = []
    with pytest.raises(httpx.HTTPStatusError):
        _llm(handler, sleeps, max_retries=2, backoff_base_s=1.0).complete("q")
    assert len(calls) == 3 and sleeps == [1.0, 2.0]


def test_does_not_retry_client_errors() -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(401)

    sleeps: list[float] = []
    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        _llm(handler, sleeps).complete("q")
    assert len(calls) == 1 and sleeps == []
    assert "secret-key" not in str(excinfo.value)


@pytest.mark.parametrize("content", [None, "", "   "])
def test_empty_content_raises_a_clear_error(content: str | None) -> None:
    llm = _llm(lambda _: _ok(content, finish_reason="length"), max_tokens=16)
    with pytest.raises(LLMEmptyResponseError, match="MIFID_LLM_MAX_TOKENS") as excinfo:
        llm.complete("q")
    message = str(excinfo.value)
    assert "'length'" in message and "max_tokens=16" in message


def test_get_llm_builds_it_from_settings() -> None:
    settings = Settings(llm_provider="openai_compatible", llm_model="gemini-x",
                        llm_base_url="https://host/v1/", llm_api_key="k", llm_timeout_s=9.0,
                        llm_max_tokens=77, llm_max_retries=5, llm_backoff_base_s=0.5)  # fmt: skip
    llm = get_llm(settings)
    assert isinstance(llm, OpenAICompatibleLLM)
    assert llm.url == "https://host/v1/chat/completions"
    assert (llm.max_tokens, llm.max_retries, llm.backoff_base_s) == (77, 5, 0.5)


def test_get_llm_requires_base_url_and_key() -> None:
    with pytest.raises(ValueError, match="MIFID_LLM_API_KEY"):
        get_llm(
            Settings(llm_provider="openai_compatible", llm_base_url="https://h", llm_api_key=None)
        )
    with pytest.raises(ValueError, match="MIFID_LLM_BASE_URL"):
        get_llm(Settings(llm_provider="openai_compatible", llm_base_url=None, llm_api_key="k"))


def test_chat_reports_finish_reason_and_json_mode() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok('{"a": 1', finish_reason="length")

    llm = _llm(handler)
    completion = llm.chat("q", json_mode=True)
    assert completion.text == '{"a": 1' and completion.truncated
    assert json.loads(seen[0].content)["response_format"] == {"type": "json_object"}
    assert llm.complete("q") == '{"a": 1'  # complete() only warns on truncation
    assert "response_format" not in json.loads(seen[1].content)
