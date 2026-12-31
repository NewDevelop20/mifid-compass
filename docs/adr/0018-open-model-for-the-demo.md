# ADR 0018 — Gemma 4 12B as the open model of the live demo

- **Status:** accepted on 2026-12-28; the speed on ZeroGPU is still to be measured
- **Date:** 2026-12-24

## Context

The live demo has a budget of zero and cannot use the free tier of the Gemini API: its terms
ask for the paid service when the users are in the EEA. An open model on Hugging Face ZeroGPU
needs no key. It must cite as reliably as the current generator, because citations are the
point of the project. ADR 0017 covers the static demo, which does not depend on this one.

## Measurement

43 dev questions, same retrieval, same judge (gpt-oss-120b), greedy decoding, no reasoning.
The models ran on a free Kaggle GPU (two T4) and the benchmark read their answers from the
cache (`docs/eval/generation-benchmark.md` §6). The generator column is the report
`g2-gen-v2-dev`, made with Gemini.

| | Gemini, `answer-v2` | Qwen3.5-9B, `answer-v2` | Gemma 4 12B, `answer-v2` |
|---|---|---|---|
| answer_correctness | 0.325 | 0.398 | 0.354 |
| faithfulness | 1.000 | 0.875 | 0.992 |
| citation_recall | 1.000 | 0.656 | 0.981 |
| false_abstention | 0.163 | 0.023 | 0.048 |
| generator errors | 0 | 0 | 1 |
| out of corpus, abstained (of 12) | 8 | 12 | 11 |
| median time on two T4 | – | 68 s | 117 s |

Paired permutation tests:

- **Qwen against Gemini: REJECT.** Significant loss in faithfulness (p 0.003) and citation
  recall (p 0.001). It fills the citation list but forgets the markers in the text.
- **Gemma against Gemini: no loss detected.** `eval.compare` says ACCEPT for fewer
  non-answers (0.214 to 0.048, p 0.017), but it leaves out the question where Gemma failed.
  Counted as a non-answer, the difference is no longer significant (0.209 to 0.070, p 0.07).
  We therefore claim that Gemma is not worse, and not that it is better.
- **Gemma against Qwen: ACCEPT**, for faithfulness (p 0.002) and citation recall (p 0.001).

## Decision

- **Gemma 4 12B (`google/gemma-4-12B-it`, revision `43c9d01`) with the default prompt.**
  Its model page lists the Apache 2.0 licence.
- **The default prompt and the default generator do not change.** Gemini stays for own use
  and for CI.
- **A looping answer must become an error message in the demo**, with a lower limit of new
  tokens than the 4,096 of the benchmark.

## Alternatives rejected

- **Qwen3.5-9B with a prompt that asks for statements and their sources** (the code writes the
  markers). `answer-v3` returned 23 empty answers out of 71. `answer-v4` fixed that and the
  missing markers, but left 9 of the 43 questions unanswered. Both stay as experiments.
- **A quantized Gemma:** it was not needed to fit two T4, and it would be another model to
  measure.

## Consequences

- **Speed is the open risk.** 117 s per answer on two T4 is too slow for a live demo. ZeroGPU
  has a faster GPU, but it is not measured: the account can use it from about 2027-01-22. If
  it is too slow there, the static demo stays as the only one.
- One of the 43 questions loops until the token limit, and one answer could not be judged
  (the request was too large for the judge's free tier).
- The out-of-corpus figure of Gemini comes from a report made before the scope filter, so it
  is not comparable.
- These are dev figures, and two models and three prompts were tried on them. The test split
  confirms the choice once, at the end of the phase (ADR 0006).
