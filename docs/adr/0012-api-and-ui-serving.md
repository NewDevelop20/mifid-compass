# ADR 0012 — Serving: a FastAPI service with one shared pipeline and a Streamlit client

- **Status:** accepted
- **Date:** 2026-12-21

## Context

Phase 7 turns the command-line pipeline (`generation.ask`) into a local system: an HTTP API
(`/ask`, `/health`), a demo UI that shows the cited sources, and a Docker Compose stack. The
pipeline holds heavy objects: bge-m3 (~2.3 GB), the bge-reranker-v2-m3 cross-encoder, and a
Qdrant client. The index is usually Qdrant's embedded mode, which allows one process. Everything
runs on CPU on a laptop, with a free-tier LLM.

## Decision

**One pipeline, loaded at start-up.** `api/service.py:build_service` builds the retriever,
the `AnswerGenerator` and the tracer once, in the FastAPI lifespan. Requests share them, and
the first request is not slow.

**Requests are serialised.** `/ask` is a sync endpoint (FastAPI runs it in its thread pool),
and `AskService` holds a lock around retrieval + generation. Three reasons:
1. embedded Qdrant allows a single client;
2. the models are CPU-bound, so two concurrent requests only slow each other down;
3. `AnswerGenerator.last_sources` is per-call state.
For a single-user demo this costs nothing. Higher throughput would need a Qdrant server,
several workers with one model copy each, or a separate embedding service (Phase 8+).

**The service retrieves, then generates, in two traced stages.** It calls the retriever and
`AnswerGenerator.answer_from_hits` separately, so the latency of each stage is measured
(ADR 0013) and `k` can be overridden per request without rebuilding the generator.

**The response is the contract.** `AskResponse` = the `GeneratedAnswer` of Phase 5 unchanged,
plus the **text of the cited sources** (what the LLM saw, so the UI can expand them),
timings per stage, tokens and cost, and the trace id (also in the `X-Trace-Id` header).

**Errors are mapped, not hidden.** An unusable LLM answer (truncated, empty, invalid JSON
after repair) is a 502. A provider rate limit (HTTP 429) is a 503 with the provider's
`Retry-After`. A missing index does not crash the process: the API starts, `/health` answers
503 with the reason, and `/ask` refuses. A crash loop in Docker would hide the reason.

**The UI is a thin HTTP client.** `app/ui.py` (Streamlit) only talks to the API through
`api/client.py` (typed with the same Pydantic models). It never imports the pipeline, so its
image has no torch, and the API stays the only contract. Each cited source is an expander
with its layer, language, the model's quote and the source text.

**Docker Compose.** One `Dockerfile`, with the extras chosen by a build argument (`api`:
FastAPI + index on CPU-only torch; `ui`: Streamlit). The API mounts `./data` (the index
built on the host, the manifest, the traces) and a Hugging Face cache, so the models are not
re-downloaded. Embedded Qdrant is the default. The `qdrant` service is used when
`MIFID_COMPOSE_QDRANT_URL` is set. Host values such as `localhost` URLs are overridden,
because inside a container they point at the container.

## Alternatives considered

- **Async endpoints with an async LLM client:** the bottleneck is CPU inference and a
  per-process index lock, not I/O. Async would add complexity without throughput.
- **Several Uvicorn workers:** each one loads ~4.5 GB of models, and embedded Qdrant cannot
  be shared between processes.
- **UI importing the pipeline directly (Streamlit only, no API):** simpler for a demo, but it
  couples the UI to torch and leaves no API for other clients or for the Phase 8
  integration tests.
- **Gradio:** comparable. Streamlit was already in the plan and the stack, and its
  expanders fit the "sources you can unfold" requirement.
- **Streaming the answer (SSE):** the answer is a JSON object validated as a whole
  (ADR 0010), so tokens cannot be shown before validation without a second format.

## Consequences

- `docker compose up -d --build api ui` serves the UI on :8501 and the API on :8000.
- Throughput is one request at a time. That is acceptable for the demo and documented.
- Rate limits for the public demo (Phase 8) belong in front of `/ask`, not inside it.
