# ADR 0016 — Claude API provider through the official SDK, behind the same LLM contract

- **Status:** accepted; tested against a mocked transport only, never against the real API
- **Date:** 2026-12-22

## Context

The LLM layer promises three swappable options: local (Ollama), a free-tier API and the Claude
API. `anthropic` was accepted by the settings but raised `NotImplementedError`. The Claude API
has no free tier and the project's budget is zero, so it stays optional: nothing in the
default setup, the benchmarks or CI may need it.

## Decision

- **The official `anthropic` SDK, as the optional extra `claude`.** It is imported only when
  `MIFID_LLM_PROVIDER=anthropic` (or `MIFID_JUDGE_PROVIDER`), so the other providers do not
  need it. It is also in the dev group, so CI type-checks and tests the provider.
- **The provider adapts to the existing contract, not the other way round.** SDK errors become
  the `httpx` errors that the API and the benchmark already handle, and `max_tokens` becomes
  `finish_reason="length"`. No caller changes.
- **A refusal is an error** (`LLMRefusedError`). It is not reported as an abstention, which
  would count a provider policy as a decision of our pipeline.
- **No automatic fallback to another model.** The API can rerun a refused request on a
  different model. Here the model name identifies benchmark runs and cache entries, so an
  answer must come from the model that was asked.
- **`Retry-After` keeps its cap** (`MIFID_LLM_MAX_RETRY_AFTER_S`). The SDK would wait as long
  as the server says, and `/ask` requests are serialised.

## Alternatives rejected

- **A hand-written `httpx` client**, like the OpenAI-compatible one: no new dependency, but it
  reimplements retries, error types and API versioning.
- **Claude's OpenAI-compatible endpoint** with the existing provider: no code, but it is a
  compatibility layer that hides refusals and stop reasons.
- **LiteLLM or similar:** a heavy dependency for three providers.

## Consequences

- Current Claude models reject `temperature` and `seed`: two runs can differ. The call cache
  still makes a benchmark repeatable.
- `json_mode` has no equivalent without a schema and is ignored. The prompts ask for JSON, and
  the parser validates it with one repair turn.
- Thinking counts against the output budget: use `MIFID_LLM_MAX_TOKENS=8192` or so.
- Prices are in `configs/observability.yaml`, so traces report the cost of each query.
- Docker Compose does not install the extra: add `--extra claude` to the `api` service's
  `EXTRAS` to use it there.
- Before relying on it: one real `generation.ask` call, then the dev benchmark, both paid.
