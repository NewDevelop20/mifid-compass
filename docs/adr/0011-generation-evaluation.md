# ADR 0011 — Generation evaluation: RAGAS-style metrics without RAGAS, a cross-provider judge and resumable runs

- **Status:** accepted
- **Date:** 2026-12-17

## Context

Phase 6 must measure the answers of the cited generator (ADR 0010), not only the retrieval.
The plan asks for these measures:

- RAGAS faithfulness and answer correctness;
- an own citation-precision metric;
- the correct-abstention rate on the 12 out-of-scope questions;
- a calibration check of the confidence label;
- a measure of the language and layer skew seen in the first Gemini run, where a Spanish
  question got a context of Ley 6/2023 articles and no EU level 1 or level 2 provision.

The constraints are the project's:

- **Zero budget.** The generator is Gemini 2.5 Flash on the free tier. The only free judge
  from a different provider is Groq. Since 14 December 2026 its free tier gives about 100
  requests per day per model, and `openai/gpt-oss-120b` is capped at 8K tokens per minute.
- **No heavy frameworks** unless an ADR justifies one.
- **CI has no keys**, so the real benchmark runs on the user's PC.

## Decision

### The metrics are implemented in the project, not imported from `ragas`

`ragas` 0.4.4 depends on langchain, langchain-community, langchain-openai, datasets,
instructor and openai, among others. Using it would cost three things:

- the dependency weight that the project avoids;
- its own LLM wrappers instead of our swappable `LLM` protocol;
- its own retries and caching, which do not fit two free tiers with daily limits.

The metrics that matter are short definitions, so they are implemented explicitly in
`eval/judge.py` and `eval/generation_metrics.py`. They are pure, typed and tested:

- **Faithfulness** (RAGAS): claims supported by the sources shown to the judge, divided by
  the number of claims.
- **Answer correctness** (RAGAS): statements are classified as TP, FP or FN against the
  reference answer. F1 = TP / (TP + (FP + FN) / 2). The score is 0.75 × F1 + 0.25 × the
  bge-m3 cosine of the answer and the reference. Statement precision and recall are also
  reported, because the ESMA reference answers are long and recall punishes concise
  answers.
- **Citation precision and recall** (own, in the style of ALCE). Precision counts the
  (claim, cited source) pairs where the cited source supports the claim, over all pairs.
  Recall counts the claims backed by one of their own citations, over all claims.
- **Label citation precision** (deterministic). It counts the cited units that are golden
  labels, at act level. It is a lower bound, because the labels are incomplete.
- **Abstention.** On out-of-scope questions, the correct-abstention rate. On golden items,
  the false-abstention rate. An abstained golden item scores 0 answer correctness and has
  no faithfulness, so abstaining cannot raise the metrics.
- **Context diagnostics** (deterministic). These are the recall of golden units among the
  sources given to the generator, and the share of Spanish sources and of each layer.
- **Calibration.** Mean answer correctness, and the share of answers at or above 0.5, for
  each confidence label.

The trade-off is that the numbers are "RAGAS-style" and not RAGAS. The prompts differ, and
the report says so. The definitions are the same, so a later cross-check with `ragas` in a
separate environment stays possible.

### Judge: another provider, two calls per answered question

The generator does not grade itself. The judge is configured separately with
`MIFID_JUDGE_*` (`Settings.judge_settings()`), and the default is Groq `openai/gpt-oss-120b`.
A run warns when the judge and the generator are the same model.

The judge makes two calls for each answered golden item, and none for abstentions or
out-of-scope questions:

1. **Support.** The judge splits the answer into claims. For each claim it lists the ids
   cited for it and the ids that support it. Faithfulness and citation precision and recall
   all come from this one call. RAGAS uses two calls for this (extraction, then
   verification).
2. **Correctness.** The judge classifies the statements as TP, FP or FN against the
   reference answer.

**Faithfulness is checked against the cited sources only** (`faithfulness_context: cited`).
This is stricter than RAGAS, which checks against the whole context: a claim that is true
in an uncited source counts as unsupported. It is chosen for two reasons:

- the 10-source context (about 8K tokens) does not fit in a judge call under Groq's 8K
  tokens per minute;
- in this product an uncited claim is a defect anyway.

`faithfulness_context: all` gives the RAGAS definition, for a judge without that limit
(for example a local Ollama model).

### Resumable, paced and cached runs

Every LLM call goes through `llm/cache.py:CachedLLM`, for the generator and the judge alike:

- **Cache.** Each call is keyed by the sha256 of model, system prompt, prompt and JSON mode.
  It is appended to `data/cache/llm_calls.jsonl` and flushed at once. Truncated answers are
  not cached.
- **Pacing.** `min_interval_s` spaces the real calls of each model, so the runs stay under
  the per-minute limits.
- **Quota stop.** An HTTP 429 that remains after the retries stops the run. It writes a
  `.partial.json` report and exits with code 3. Running the same command again, the next
  day, resumes from the cache.

The generator and the judge run at temperature 0, so the cache returns the answer the
provider would give again. If the cache file is committed, the benchmark can be reproduced
without keys.

### Protocol for the skew levers

The levers for the language and layer skew are screened with **retrieval only**, which
costs no LLM calls (`eval.retrieval --questions es`):

- EU norms and Ley 6/2023 in separate layer groups
  (`configs/experiments/retrieval-eu-national.yaml`);
- graph expansion restricted to EU targets (`expansion.target_layers`,
  `configs/experiments/retrieval-graph-eu.yaml`);
- both levers together.

The retrieval report adds `layer_<layer>` and `lang_es` to its layer mix. The bilingual
query was already measured in Phase 4 and was not significant.

Only a lever that the ADR 0006 rule accepts on dev goes to the full generation benchmark,
against the default. The final configuration is then run once on test. Generation runs are
compared with `eval.compare … --metrics answer_correctness faithfulness …`, and each metric
is paired on the items where both runs define it.

## Consequences

- **Daily budget.** A full dev run takes about 57 generator calls (45 golden and 12
  out-of-scope questions) and up to 90 judge calls. That is about one judge-day on the Groq
  free tier, so the benchmark is planned as a few runs, not a sweep.
- **Judge bias.** An LLM judge has its own biases: leniency, and preferring longer answers.
  The judge prompts are versioned (`JUDGE_PROMPT_VERSION`). Checking the judge's agreement
  on a sample of verdicts labelled by hand is the next step for the metrics' validity.
- **Small samples.** With 45 dev items and 12 out-of-scope questions, the intervals are
  wide. The abstention rate, in particular, moves by 8 points per question. The reports
  show bootstrap intervals, and the calibration table is read as indicative.
- **Correctness depends on the reference style.** ESMA references are long. A correct but
  short answer gets FN statements, and true content from other sources counts as FP. The
  statement precision and recall are reported so that this effect is visible.

## Revisions after the dev runs (2026-12-21)

The first dev runs changed the harness. The results are in
`eval/reports/generation_benchmark.md`.

- **Prompt `answer-v2` adopted.** It sets an explicit scope and abstains only when the
  question is out of scope or no source is relevant; otherwise it gives a partial answer
  that states the gap. Prompt versions are selectable with `prompt_version` in
  `configs/generation.yaml`, and published versions are never edited, so cached runs stay
  reproducible. Dev results, 45 paired items, `answer-v1` → `answer-v2`:
  - answer correctness: 0.220 → 0.301 (p = 0.002);
  - false abstention: 0.511 → 0.178 (p = 0.001);
  - no significant loss.
  It was confirmed once on the test split (23 paired items):
  - answer correctness: 0.207 → 0.285 (p = 0.042);
  - false abstention: 0.478 → 0.174 (p = 0.011).
  `answer-v1` is kept in `configs/experiments/generation-prompt-v1.yaml`.
- **`judge-v2`: gap statements are not scored.** The judge flags claims that only say "the
  sources do not settle X". Such claims say nothing about the regulation, so counting them
  as unsupported penalised exactly the behaviour `answer-v2` asks for. An answer made only
  of gaps is a disguised abstention: it is counted in the new `non_answer` metric (lower
  is better), next to `false_abstention`.
- **Direction-aware verdict.** `eval.compare` treated every metric as higher-is-better, and
  rejected the 33-point drop in false abstention as a "loss". `LOWER_IS_BETTER` now drives
  both the verdict and the better/worse counts.
- **Quota stop.** A 429 whose `Retry-After` exceeds `MIFID_LLM_MAX_RETRY_AFTER_S` (default
  120 s) now fails at once, so the run stops with exit code 3. Before, it slept for hours,
  as Groq's per-day limit asks.
- **Judge validation.** `eval.judge_agreement` exports a blind, seeded sample of claim
  verdicts for labelling by hand, and reports agreement, Cohen's kappa and the lenient and
  strict errors. All 80 factual claims of `answer-v2` on dev were judged supported, which
  can be true (the generator only cites sources, and the judge sees only the cited ones) or
  judge leniency. The labelled sample is what tells them apart.

## Revision (2026-12-22): the generator is requested by its current name

`gemini-2.5-flash` was retired. Google routes that name to `gemini-3.5-flash-lite` since
2026-12-01 ([deprecations](https://aistudio.google.com/docs/deprecations?hl=en)), so the
documented configuration now requests `gemini-3.5-flash-lite`. Requesting an alias hides
which model answers, and it can change again without notice.

- **Past results keep the name they were requested with.** Reports and the LLM cache are not
  relabelled. All the Phase 6 runs are later than 2026-12-01, so the same model most likely
  wrote those answers, but the endpoint did not record it.
- **The cache does not carry over.** Its key includes the requested name, so a run with the
  new name calls the generator again. No re-run is needed for this change alone.
- **The price table keeps both names**, so old traces are still priced.

## Revision (2026-12-28): result of the check of the judge

The author labelled the 20 sampled claims on 2026-12-22, reading the sources that the judge saw.
Both said "supported" for all 20. With no error in 20, the rate of lenient verdicts could still be
as high as 16 % (95 % Wilson interval). The sample has no unsupported claim, so it does not show
that the judge can detect one. The next check would be a negative control, with claims altered on
purpose.
