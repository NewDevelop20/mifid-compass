"""Claude API provider (``MIFID_LLM_PROVIDER=anthropic``, ADR 0016). Paid: no free tier.

Built on the official ``anthropic`` SDK (extra ``claude``), adapted to the contract the other
providers already have, so callers do not know which one is running:

- **Errors.** SDK errors become the ``httpx`` errors callers handle: `httpx.HTTPStatusError`
  (with status and headers, so a 429 still stops a benchmark cleanly) and
  `httpx.TransportError`.
- **Stop reasons.** ``end_turn`` -> ``"stop"``; ``max_tokens`` and a full context window ->
  ``"length"`` (the caller's truncation policy applies). A refusal raises `LLMRefusedError`:
  its partial text must not be used as an answer.
- **Retries.** The SDK retries 408/409/429/5xx and connection errors, but obeys any
  ``Retry-After``, even hours. Above `max_retry_after_s` the retry is cancelled.
- **No sampling parameters.** Current Claude models reject ``temperature``, so runs are not
  deterministic: only the call cache (`llm.cache`) makes a benchmark repeatable.
- **`json_mode` is ignored.** The API has no "any JSON object" switch, only full schemas.
  The prompts already ask for JSON and the callers validate it and repair it once.
"""

import logging

import anthropic
import httpx
import httpx2

from mifid_compass.llm import (
    TRUNCATED,
    Completion,
    LLMEmptyResponseError,
    LLMRefusedError,
    Usage,
    _text_of,
)

log = logging.getLogger(__name__)

_FINISH_REASONS = {
    "end_turn": "stop",
    "max_tokens": TRUNCATED,
    "model_context_window_exceeded": TRUNCATED,
}


class AnthropicLLM:
    def __init__(
        self,
        model: str,
        api_key: str,
        base_url: str | None = None,
        timeout_s: float = 120.0,
        max_tokens: int = 1024,
        max_retries: int = 3,
        max_retry_after_s: float = 120.0,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self.name = f"anthropic:{model}"
        self.model = model
        self.max_tokens = max_tokens
        self.max_retry_after_s = max_retry_after_s
        # The key lives only in the client: never in `name`, logs or errors.
        self._client = anthropic.Anthropic(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_s,
            max_retries=max_retries,
            http_client=anthropic.DefaultHttpxClient(
                transport=transport, event_hooks={"response": [self._cap_retry_after]}
            ),
        )

    def _cap_retry_after(self, response: httpx2.Response) -> None:
        """Cancel the SDK's retry when the server asks for a longer wait than allowed."""
        try:
            retry_after = float(response.headers.get("Retry-After", ""))
        except ValueError:
            return
        if retry_after > self.max_retry_after_s:
            log.warning("%s: HTTP %d with Retry-After %.0f s (> %.0f s): giving up",
                        self.name, response.status_code, retry_after,
                        self.max_retry_after_s)  # fmt: skip
            response.headers["x-should-retry"] = "false"  # the SDK obeys this header

    def _create(self, prompt: str, system: str | None) -> anthropic.types.Message:
        try:
            return self._client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=system or anthropic.omit,
                messages=[{"role": "user", "content": prompt}],
            )
        except anthropic.APIStatusError as e:
            request = httpx.Request(e.request.method, str(e.request.url))
            response = httpx.Response(
                e.status_code, headers=dict(e.response.headers), request=request
            )
            raise httpx.HTTPStatusError(
                f"{self.name}: HTTP {e.status_code}: {e.message}",
                request=request,
                response=response,
            ) from e
        except anthropic.APITimeoutError as e:
            raise httpx.TimeoutException(f"{self.name}: {e}") from e
        except anthropic.APIConnectionError as e:
            raise httpx.ConnectError(f"{self.name}: {e}") from e

    def chat(self, prompt: str, system: str | None = None, json_mode: bool = False) -> Completion:
        message = self._create(prompt, system)
        if message.stop_reason == "refusal":
            category = message.stop_details.category if message.stop_details else None
            raise LLMRefusedError(f"{self.name} refused to answer (category={category!r})")
        text = "".join(b.text for b in message.content if b.type == "text").strip()
        if not text:
            raise LLMEmptyResponseError(
                f"{self.name} returned no text (stop_reason={message.stop_reason!r}, "
                f"max_tokens={self.max_tokens}); thinking is spent from max_tokens: "
                "raise MIFID_LLM_MAX_TOKENS"
            )
        reason = message.stop_reason
        return Completion(
            text,
            _FINISH_REASONS.get(reason, reason) if reason else None,
            Usage(message.usage.input_tokens, message.usage.output_tokens),
        )

    def complete(self, prompt: str, system: str | None = None) -> str:
        return _text_of(self.name, self.chat(prompt, system))
