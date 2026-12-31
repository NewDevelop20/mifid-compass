# ADR 0010 — Cited answer generation with source ids and structured output

- **Status:** accepted
- **Date:** 2026-12-17

## Context

Phase 5 turns the retrieval output (children with their parent units, `retrieval/layered.py`)
into an answer for compliance users. Every claim must be traceable to an article, paragraph,
guideline or Q&A. When the sources do not cover the question, the system must say so
instead of guessing. The output feeds the Phase 6 evaluation (faithfulness, citation
accuracy), so it has to be machine-readable. The LLM layer is swappable (Ollama, Gemini
through its OpenAI-compatible endpoint, Claude later), and small local models are part of
the target.

## Decision

**Numbered sources.** `generation/context.py` groups the hits by unit (doc_id, unit_id), in
rank order, and shows each unit as one source `[S<n>]`. A source carries its act title (from
the manifest), its canonical citation from chunking (`Art. 25.2; Art. 25.6`, `¶19`,
`Q&A 2.5`), its layer and language, and the text of its retrieved children. Two limits
apply: `context.max_sources`, and a budget of approximate tokens, `context.max_tokens`. The retrieval is asked for `k` = 50 chunks (the Phase 4 evaluation depth), because the chunks of one unit come together and 10 chunks can be only 3-4 units. The
first source is always kept and is cut if it does not fit. `context.mode: parents` uses the
whole unit instead of the children, so the two modes can be compared in Phase 6.

**The LLM cites ids, not references.** The prompt (`generation/prompts.py`, versioned by
`PROMPT_VERSION`) requires an `[S<n>]` marker after every statement. The generator maps the
ids to the canonical citation deterministically. A citation can therefore be wrong (it
points at the wrong source) but never invented. Ids that are not in the context are
removed from the text and reported in `invalid_citations`.

**Structured output with Pydantic.** The model returns a JSON object
`{answer, citations[{source, quote}], confidence, abstained}` (`LLMAnswer`). The parser
accepts code fences and text around the object. If the reply is invalid, the error is sent
back for `repair_attempts` extra turns, and an `AnswerParseError` is raised after that. When
`json_mode` is on, the providers are asked for JSON (`response_format: json_object`, or
Ollama `format: json`). The result, `GeneratedAnswer`, records the resolved citations, the
warnings, the prompt version and the model.

**Abstention in three places.**
1. No sources: the generator abstains without calling the LLM.
2. The prompt tells the model to set `abstained` when the context is not enough.
3. Cite or abstain: an answer with no valid citation is replaced by the configured
   abstention message.

Retrieval scores are not used as a threshold, because RRF scores are not calibrated.

**Confidence.** The model's own label (`high | medium | low`) is capped at `medium` in three
cases: an id was invalid, the answer has no inline markers, or every citation is a Q&A.
Abstentions are always `low`. Self-reported confidence is poorly calibrated. Calibrating it
against the golden set belongs to Phase 6.

**Truncation is an error.** `LLM.chat` returns a `Completion(text, finish_reason)`, and
providers report `finish_reason` as they receive it (Ollama: `done_reason`). The generator
raises `LLMTruncatedError` on `"length"`, because a truncated JSON object cannot be
validated, and a repair turn would be cut again. `complete()` (used by query translation)
only logs a warning.

## Alternatives considered

- **Free-text citations ("art. 25.2 MiFID II") parsed afterwards:** the model invents numbers,
  and validating them needs a fragile parser. Ids reduce the problem to set membership.
- **Function calling / tool schemas for the output:** every provider implements them
  differently, and small Ollama models handle them poorly. A JSON object plus Pydantic works
  everywhere.
- **instructor, LangChain or LlamaIndex output parsers:** an extra dependency and framework
  for about 60 lines of parsing and repair. This goes against the project's
  no-heavy-frameworks rule.
- **Abstaining on a retrieval-score threshold:** the hybrid and RRF scores are rank-based
  and not comparable across queries.
- **Truncation as a warning:** the structured output is lost anyway, and a silent partial
  answer is worse than a clear error with the fix (`MIFID_LLM_MAX_TOKENS`).

## Consequences

- Answers are reproducible (temperature 0) and carry `prompt_version` and `model`, so
  generation runs can be compared against the golden set in Phase 6.
- Thinking models spend reasoning tokens from the output budget. Cited answers need
  `MIFID_LLM_MAX_TOKENS` of about 4096 with gemini-2.5-flash.
- A wrong but valid id (the model cites a source that does not support the claim) is not
  caught here. That is what the faithfulness and citation metrics of Phase 6 measure.
