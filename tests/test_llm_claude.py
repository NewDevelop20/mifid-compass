"""Claude API provider over a mocked HTTP transport (no network, no real key, no cost)."""

import json
import sys
from collections.abc import Callable
from typing import Any

import httpx
import httpx2
import pytest

from mifid_compass.config import Settings
from mifid_compass.llm import LLMEmptyResponseError, LLMRefusedError, Usage, get_llm
from mifid_compass.llm.claude import AnthropicLLM
from mifid_compass.observability.config import load_observability_config

Handler = Callable[[httpx2.Request], httpx2.Response]


def _message(text: str | None, stop_reason: str = "end_turn", **extra: Any) -> httpx2.Response:
    content: list[dict[str, Any]] = [{"type": "thinking", "thinking": "", "signature": "s"}]
    if text is not None:
        content.append({"type": "text", "text": text})
    return httpx2.Response(200, json={
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-x",
        "content": content, "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 12, "output_tokens": 34}, **extra,
    })  # fmt: skip


def _llm(handler: Handler, **kwargs: Any) -> AnthropicLLM:
    return AnthropicLLM("claude-x", "secret-key", "https://host",
                        transport=httpx2.MockTransport(handler), **kwargs)  # fmt: skip


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    record: list[float] = []
    monkeypatch.setattr("time.sleep", record.append)
    return record


def test_posts_one_turn_without_sampling_parameters() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return _message("  OK  ")

    llm = _llm(handler, max_tokens=64)
    completion = llm.chat("hola", system="sys", json_mode=True)
    assert completion.text == "OK"  # the thinking block is not part of the answer
    assert completion.finish_reason == "stop"
    assert completion.usage == Usage(12, 34)
    assert str(seen[0].url) == "https://host/v1/messages"
    assert "secret-key" in seen[0].headers["Authorization"]
    assert json.loads(seen[0].content) == {
        "model": "claude-x", "max_tokens": 64, "system": "sys",
        "messages": [{"role": "user", "content": "hola"}],
    }  # fmt: skip
    assert llm.name == "anthropic:claude-x"


def test_system_is_left_out_when_there_is_none() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return _message("OK")

    assert _llm(handler).complete("q") == "OK"
    assert "system" not in bodies[0]


@pytest.mark.parametrize("reason", ["max_tokens", "model_context_window_exceeded"])
def test_a_cut_answer_is_reported_as_truncated(reason: str) -> None:
    assert _llm(lambda _: _message('{"answer": "x', reason)).chat("q").truncated


def test_no_text_is_an_error_that_points_to_the_budget() -> None:
    with pytest.raises(LLMEmptyResponseError, match="MIFID_LLM_MAX_TOKENS"):
        _llm(lambda _: _message(None, "max_tokens")).chat("q")


def test_a_refusal_is_an_error_even_with_partial_text() -> None:
    details = {"type": "refusal", "category": "cyber", "explanation": None}
    with pytest.raises(LLMRefusedError, match="cyber"):
        _llm(lambda _: _message("partial", "refusal", stop_details=details)).chat("q")


def test_retries_a_rate_limit(sleeps: list[float]) -> None:
    responses = [httpx2.Response(429, headers={"Retry-After": "7"}), _message("done")]
    assert _llm(lambda _: responses.pop(0)).complete("q") == "done"
    assert sleeps == [7.0]


def test_a_long_retry_after_fails_at_once_as_an_httpx_429(sleeps: list[float]) -> None:
    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(429, headers={"Retry-After": "3600"})

    with pytest.raises(httpx.HTTPStatusError) as info:
        _llm(handler, max_retry_after_s=60.0).chat("q")
    # what eval.generation (quota) and api.main (503 + Retry-After) read
    assert info.value.response.status_code == 429
    assert info.value.response.headers["Retry-After"] == "3600"
    assert len(calls) == 1 and sleeps == []
    assert "secret-key" not in str(info.value)


def test_connection_errors_become_httpx_transport_errors(sleeps: list[float]) -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    def hang(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    with pytest.raises(httpx.ConnectError):
        _llm(refuse, max_retries=1).chat("q")
    with pytest.raises(httpx.TimeoutException):
        _llm(hang, max_retries=1).chat("q")
    assert len(sleeps) == 2


def _settings(**kwargs: Any) -> Settings:
    return Settings(_env_file=None, llm_provider="anthropic", llm_model="claude-x", **kwargs)


def test_get_llm_builds_it_from_settings() -> None:
    llm = get_llm(_settings(llm_api_key="k", llm_max_tokens=99))
    assert isinstance(llm, AnthropicLLM)
    assert llm.model == "claude-x" and llm.max_tokens == 99


def test_get_llm_needs_a_key() -> None:
    with pytest.raises(ValueError, match="MIFID_LLM_API_KEY"):
        get_llm(_settings())


def test_get_llm_says_how_to_install_the_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, "mifid_compass.llm.claude")
    monkeypatch.setitem(sys.modules, "anthropic", None)
    with pytest.raises(RuntimeError, match="--extra claude"):
        get_llm(_settings(llm_api_key="k"))


def test_the_documented_models_have_a_price() -> None:
    cfg = load_observability_config(Settings(_env_file=None).observability_config_path)
    cost = cfg.cost("anthropic:claude-opus-5-6", Usage(1_000_000, 1_000_000))
    assert cost == pytest.approx(24.0)
