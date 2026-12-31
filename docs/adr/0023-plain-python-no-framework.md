# ADR 0023 — Plain Python modules instead of an orchestration framework

- **Status:** accepted
- **Date:** 2026-12-28 (records a decision that dates from the start of the project)

## Context

LangChain, LlamaIndex and similar frameworks offer loaders, retrievers, prompts and evaluation ready
to use. This project has a fixed pipeline (search, expand, generate, check), and its difficult
parts are specific to the domain: legal structure, cross-references, and citations that can be verified.

## Decision

The pipeline is plain, typed Python. Each stage is a module with Pydantic models at its borders,
and its settings are in YAML. The LLM is behind one small protocol (`LLM`), with a provider for
each API. A framework needs an ADR that justifies it.

## Alternatives considered

- **LangChain or LlamaIndex for the whole pipeline.** The generic parts would be shorter, but the
  parsers, the chunking, the layered search and the graph would still be our own code, now written
  against someone else's abstractions.
- **A framework for one part.** Considered twice and rejected with its reasons: output parsers
  (ADR 0010) and `ragas` (ADR 0011), which brings LangChain with it.

## Consequences

- Every step can be read, tested and measured on its own, which the ablation needs.
- The base install has four dependencies. The heavy ones are optional extras.
- Retries, caching, tracing and JSON repair had to be written and tested here. Some bugs came with
  them, such as a client that slept for hours on a daily quota (ADR 0011).
- **When to revisit it:** if the assistant needs several steps that depend on each other, with state
  and tools (for example, an agent that checks a whole document), an orchestrator may pay off.
