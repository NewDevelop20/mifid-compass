# ADR 0013 — Observability: an in-house tracer with a local JSONL sink and Langfuse over OTLP

- **Status:** accepted
- **Date:** 2026-12-21

## Context

The README promises operational metrics (p50/p95 latency, cost per query) and the plan
names Langfuse. A request has few steps: retrieval (with an optional LLM translation call),
then one or two LLM calls for the answer (a repair turn when the JSON is invalid). The
budget is zero, and the project avoids heavy frameworks. Langfuse removed its legacy
ingestion API on 2026-11-16; OpenTelemetry (OTLP/HTTP) is now the supported way to send
traces without its SDK.

## Decision

**A minimal tracer** (`observability/tracing.py`, ~200 lines). It uses the OpenTelemetry
data model: a trace id, span ids, parents, start and end times in Unix nanoseconds,
attributes and an error status. `Tracer.trace("ask")` opens the root span. `Tracer.span()`
nests under the innermost open span through a context variable. When the root closes, the
tokens and cost of its generation spans are summed onto it.

**What is recorded per request:**
- spans `retrieval` (kind retriever: k, hits, units) and `generation` (sources, citations,
  abstention, confidence);
- one `llm.chat` span (kind generation) per LLM call, written by `TracedLLM`, a wrapper
  around any `LLM`. It records the model, `finish_reason`, prompt and completion tokens, the
  cost, and optionally the prompt and the answer.

**Tokens come from the provider.** `Completion.usage` is filled from the OpenAI-compatible
`usage` and from Ollama's `prompt_eval_count` / `eval_count`. Missing usage is flagged
(`usage_reported: false`), not guessed. Cached answers (the eval cache) have no usage, which
is correct: they cost nothing.

**Cost comes from a price table.** `configs/observability.yaml` prices are per million
tokens, keyed by model id. The free tiers are priced at 0, so the cost is reported as 0, not
unknown. A model with no price gets no cost. A paid model can be added to estimate what
the same traffic would cost.

**Two sinks, exported in a background thread.** Exporting never adds latency, and a failing
sink only logs a warning: observability must not break `/ask`.
1. `JsonlSink` (always on): one line per request under `data/traces/`.
   `python -m mifid_compass.observability.report` prints p50/p95 per stage, tokens and cost
   per query from it. This works offline and in CI.
2. `LangfuseOtlpSink` (when `MIFID_LANGFUSE_SECRET_KEY` is set). It builds the OTLP/JSON
   payload by hand and maps our attributes to the ones Langfuse reads
   (`langfuse.observation.type`, `model.name`, `usage_details`, `cost_details`,
   `input`/`output`, `langfuse.trace.name`). Everything else goes under
   `langfuse.observation.metadata.*`. Auth: Bearer secret key + `langfuse-project-id` +
   `x-langfuse-ingestion-version: 4` (real-time ingestion), or Basic public:secret for
   self-hosted instances without project ids.

**Content capture is a setting.** The corpus is public regulation, so prompts and answers
are recorded by default (clipped to `max_content_chars`). `capture_content: false` keeps
only metrics, for when questions could contain client data.

## Alternatives considered

- **Langfuse Python SDK:** the v3+ SDK is built on the OpenTelemetry SDK. It brings global
  providers and processors and a dependency tree, for three or four spans per request. It
  would also make Langfuse the only backend.
- **OpenTelemetry SDK + OTLP exporter:** the standard, and the right choice once there are
  several services or auto-instrumentation is needed. Here it adds two to four packages and
  global state. The data model is the same, so switching later is local to this module.
- **Self-hosted Langfuse in the Compose stack:** v3 needs Postgres, ClickHouse, Redis and
  S3/MinIO. That is too heavy for a laptop demo. Langfuse Cloud's free Hobby plan is
  enough, and it stays optional because the JSONL sink covers the metrics.
- **Prometheus/Grafana metrics:** good for aggregate dashboards, but they do not show what
  happened inside one request (which sources, which prompt), and that matters most for
  debugging a RAG answer.

## Consequences

- Every `/ask` writes one trace locally. The README's operational metrics come from
  `observability.report`.
- Langfuse is one `.env` change away (`MIFID_LANGFUSE_SECRET_KEY`, `MIFID_LANGFUSE_PROJECT_ID`).
- The tracer is synchronous-context based (context variables). It is correct for the
  serialised sync service. It would need care if spans crossed threads.
