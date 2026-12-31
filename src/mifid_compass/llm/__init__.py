"""Swappable LLM layer: one protocol, chosen by MIFID_LLM_PROVIDER.

Minimal on purpose: one chat turn, deterministic settings (temperature 0, fixed seed) where
the provider accepts them, so evaluation runs are reproducible.

- `LLM`: ``chat(prompt, system=None, json_mode=False) -> Completion`` (text and
  ``finish_reason``) and ``complete(prompt, system=None) -> str``. ``json_mode`` asks the
  provider for a JSON object (``response_format`` / Ollama ``format``). Providers report
  ``finish_reason`` as is; callers decide the policy: the answer generator raises
  `LLMTruncatedError` on ``"length"`` (truncated JSON cannot be validated), ``complete``
  logs a warning.
- `OllamaLLM`: the local default, Ollama's ``/api/chat`` over HTTP (MIFID_LLM_BASE_URL,
  default http://localhost:11434; MIFID_LLM_MODEL, default qwen2.5:7b-instruct).
- `OpenAICompatibleLLM`: any ``/chat/completions`` endpoint (Gemini, Groq, OpenRouter...)
  with a bearer key; retries HTTP 429/5xx with exponential backoff (free tiers have
  per-minute limits) and fails loudly on empty content.
- `llm.claude.AnthropicLLM`: the Claude API through its official SDK (paid; extra ``claude``,
  imported only when selected; ADR 0016).
- `Completion.usage`: prompt and completion tokens when the provider reports them
  (OpenAI-compatible ``usage``, Ollama ``prompt_eval_count``/``eval_count``), for tracing.
- `FakeLLM`: canned answers for tests, records its prompts.

`get_llm(settings)` returns the configured provider.
"""

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from mifid_compass.config import Settings

log = logging.getLogger(__name__)

TRUNCATED = "length"  # finish_reason of an answer cut by the output budget


@dataclass(frozen=True)
class Usage:
    """Tokens reported by the provider for one call (observability, cost per query)."""

    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class Completion:
    text: str
    finish_reason: str | None = None
    usage: Usage | None = None  # None: the provider did not report it (or a cached answer)

    @property
    def truncated(self) -> bool:
        return self.finish_reason == TRUNCATED


class LLM(Protocol):
    name: str

    def chat(
        self, prompt: str, system: str | None = None, json_mode: bool = False
    ) -> Completion: ...

    def complete(self, prompt: str, system: str | None = None) -> str: ...


class LLMEmptyResponseError(RuntimeError):
    """The provider answered 200 but with no text (e.g. reasoning used the whole budget)."""


class LLMRefusedError(LLMEmptyResponseError):
    """The provider declined to answer: there is no usable text."""


class LLMTruncatedError(RuntimeError):
    """The answer was cut by the output budget (finish_reason == "length")."""


def _text_of(llm_name: str, completion: Completion) -> str:
    if completion.truncated:
        log.warning("%s: answer truncated by the output budget (raise MIFID_LLM_MAX_TOKENS)",
                    llm_name)  # fmt: skip
    return completion.text


def _messages(prompt: str, system: str | None) -> list[dict[str, str]]:
    messages = [{"role": "system", "content": system}] if system else []
    messages.append({"role": "user", "content": prompt})
    return messages


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _openai_usage(data: Mapping[str, Any]) -> Usage | None:
    usage = data.get("usage")
    if not isinstance(usage, Mapping):
        return None
    # completion_tokens includes the reasoning tokens of thinking models (Gemini, gpt-oss)
    return Usage(_int(usage.get("prompt_tokens")), _int(usage.get("completion_tokens")))


def _ollama_usage(data: Mapping[str, Any]) -> Usage | None:
    if "prompt_eval_count" not in data and "eval_count" not in data:
        return None
    return Usage(_int(data.get("prompt_eval_count")), _int(data.get("eval_count")))


def _is_retryable(status_code: int) -> bool:
    return status_code == 429 or status_code >= 500


class OpenAICompatibleLLM:
    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: str,
        timeout_s: float = 120.0,
        max_tokens: int = 1024,
        max_retries: int = 3,
        backoff_base_s: float = 2.0,
        max_retry_after_s: float = 120.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.name = f"openai_compatible:{model}"
        self.model = model
        self.url = f"{base_url.rstrip('/')}/chat/completions"
        self.max_tokens = max_tokens
        self.max_retries = max_retries
        self.backoff_base_s = backoff_base_s
        self.max_retry_after_s = max_retry_after_s
        self._sleep = sleep
        # The key lives only in the client headers: never in `name`, logs or errors.
        self._client = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout_s, transport=transport
        )

    def _post(self, body: dict[str, Any]) -> httpx.Response:
        for attempt in range(self.max_retries + 1):
            response = self._client.post(self.url, json=body)
            if not _is_retryable(response.status_code) or attempt == self.max_retries:
                break
            delay = self._delay(attempt, response)
            if delay > self.max_retry_after_s:
                # a per-day limit: waiting hours inside one call looks like a hang; fail now
                # (HTTP error) so callers can stop cleanly and resume later
                log.warning("%s: HTTP %d with Retry-After %.0f s (> %.0f s): giving up",
                            self.name, response.status_code, delay,
                            self.max_retry_after_s)  # fmt: skip
                break
            self._sleep(delay)
        response.raise_for_status()
        return response

    def _delay(self, attempt: int, response: httpx.Response) -> float:
        backoff = self.backoff_base_s * 2.0**attempt
        try:
            retry_after = float(str(response.headers.get("Retry-After", "")))
        except ValueError:
            return backoff
        return max(backoff, retry_after)

    def chat(self, prompt: str, system: str | None = None, json_mode: bool = False) -> Completion:
        body: dict[str, Any] = {"model": self.model, "messages": _messages(prompt, system),
                                "temperature": 0.0, "max_tokens": self.max_tokens}  # fmt: skip
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        data = self._post(body).json()
        choice = data["choices"][0]
        content = str(choice.get("message", {}).get("content") or "").strip()
        finish_reason = choice.get("finish_reason")
        if not content:
            raise LLMEmptyResponseError(
                f"{self.name} returned empty content (finish_reason="
                f"{finish_reason!r}, max_tokens={self.max_tokens}); thinking "
                "models spend reasoning tokens from max_tokens: raise MIFID_LLM_MAX_TOKENS"
            )
        return Completion(content, str(finish_reason) if finish_reason is not None else None,
                          _openai_usage(data))  # fmt: skip

    def complete(self, prompt: str, system: str | None = None) -> str:
        return _text_of(self.name, self.chat(prompt, system))


class OllamaLLM:
    def __init__(
        self,
        model: str = "qwen2.5:7b-instruct",
        base_url: str = "http://localhost:11434",
        timeout_s: float = 120.0,
        seed: int = 0,
        max_tokens: int = 512,
    ) -> None:
        self.name = f"ollama:{model}"
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.options = {"temperature": 0.0, "seed": seed, "num_predict": max_tokens}

    def chat(self, prompt: str, system: str | None = None, json_mode: bool = False) -> Completion:
        body: dict[str, Any] = {"model": self.model, "messages": _messages(prompt, system),
                                "stream": False, "options": self.options}  # fmt: skip
        if json_mode:
            body["format"] = "json"
        response = httpx.post(f"{self.base_url}/api/chat", json=body, timeout=self.timeout_s)
        response.raise_for_status()
        data = response.json()
        done_reason = data.get("done_reason")
        return Completion(
            str(data["message"]["content"]).strip(),
            str(done_reason) if done_reason is not None else None,
            _ollama_usage(data),
        )

    def complete(self, prompt: str, system: str | None = None) -> str:
        return _text_of(self.name, self.chat(prompt, system))


class FakeLLM:
    """Answers from a mapping (prompt -> answer) or a function; records every prompt.

    `finish_reason` is reported with every answer (set it to "length" to simulate a
    truncated one); `json_modes` records the ``json_mode`` of every chat.
    """

    def __init__(
        self,
        answers: Mapping[str, str] | Callable[[str], str] | None = None,
        finish_reason: str | None = "stop",
        usage: Usage | None = None,
    ) -> None:
        self.name = "fake"
        self.usage = usage
        self._answers = answers or {}
        self.finish_reason = finish_reason
        self.prompts: list[str] = []
        self.json_modes: list[bool] = []

    def _answer(self, prompt: str) -> str:
        if callable(self._answers):
            return self._answers(prompt)
        for key, answer in self._answers.items():
            if key in prompt:
                return answer
        return ""

    def chat(self, prompt: str, system: str | None = None, json_mode: bool = False) -> Completion:
        self.prompts.append(prompt)
        self.json_modes.append(json_mode)
        return Completion(self._answer(prompt), self.finish_reason, self.usage)

    def complete(self, prompt: str, system: str | None = None) -> str:
        return _text_of(self.name, self.chat(prompt, system))


def get_llm(settings: Settings) -> LLM:
    if settings.llm_provider == "ollama":
        return OllamaLLM(settings.llm_model, settings.llm_base_url or "http://localhost:11434",
                         timeout_s=settings.llm_timeout_s,
                         max_tokens=settings.llm_max_tokens)  # fmt: skip
    if settings.llm_provider == "openai_compatible":
        if not settings.llm_base_url or not settings.llm_api_key:
            raise ValueError(
                "openai_compatible needs MIFID_LLM_BASE_URL and MIFID_LLM_API_KEY to be set"
            )
        return OpenAICompatibleLLM(
            settings.llm_model,
            settings.llm_base_url,
            settings.llm_api_key,
            timeout_s=settings.llm_timeout_s,
            max_tokens=settings.llm_max_tokens,
            max_retries=settings.llm_max_retries,
            backoff_base_s=settings.llm_backoff_base_s,
            max_retry_after_s=settings.llm_max_retry_after_s,
        )
    if not settings.llm_api_key:
        raise ValueError("anthropic needs MIFID_LLM_API_KEY to be set")
    try:
        from mifid_compass.llm.claude import AnthropicLLM
    except ModuleNotFoundError as e:
        raise RuntimeError("the anthropic provider needs its SDK: uv sync --extra claude") from e
    return AnthropicLLM(
        settings.llm_model,
        settings.llm_api_key,
        base_url=settings.llm_base_url,
        timeout_s=settings.llm_timeout_s,
        max_tokens=settings.llm_max_tokens,
        max_retries=settings.llm_max_retries,
        max_retry_after_s=settings.llm_max_retry_after_s,
    )
