# ADR 0021 — Complete the paragraphs cut by the chunking

- **Status:** accepted: measured twice on dev, available but off by default
- **Date:** 2026-12-28; repeat and outcome, 2026-12-30

## Context

Asked "¿En qué casos puede una empresa ejecutar una orden sin evaluar la conveniencia?", the
system gave three of the four conditions of Article 25(4) of MiFID II, with high confidence.
The missing one is the main one: the product must not be complex (point a).

The search does find Article 25. Its paragraph 4 is longer than a chunk (400 tokens), so it is
split, and the piece retrieved starts in the middle of point (a) and holds (b), (c) and (d).
The model cannot tell that a condition is missing. The unit-level metrics cannot either: they
count the article as found when any of its chunks is.

## Options

- **Whole articles** (`context.mode: parents`). Article 25 alone is about 3,400 tokens of the
  8,000 of the context, so other sources would be dropped.
- **Other chunks** (larger, or with the start of the paragraph repeated in each piece). It
  changes every embedding: the index and all the retrieval figures would have to be redone.
- **Complete the paragraph when building the context.** The search stays as it is.

## Decision

`context.complete_paragraphs`. Once the sources are chosen, the tokens left over are spent, best
source first, on the missing pieces of the numbered paragraphs already shown:

- it never removes or reorders a source, by construction;
- a paragraph is completed whole or not at all, and only up to `max_paragraph_tokens` (2,000):
  the definitions of Article 4(1) are a single paragraph of several thousand tokens;
- a completed source is shown in document order. The others do not change by a character, so any
  difference in the answers comes from the completed ones.

`eval.context` measures it without an LLM: for the paragraphs named in the golden labels, the
share that reaches the model in part and whole, and the paragraphs shown with a piece missing.

**Acceptance rule, written before the answers were measured.** The golden answers are Q&As that
seldom depend on a cut paragraph, so a gain in correctness is not expected. It is enabled if cut
paragraphs drop significantly on dev and none of answer correctness, faithfulness, citation
precision, false abstention or correct abstention gets significantly worse.

## Results on dev (43 questions)

| metric | off | on |
|---|---|---|
| cut paragraphs per question | 1.95 | 0.98 |
| labelled paragraphs shown (n = 32) | 0.560 | 0.560 |
| labelled paragraphs shown whole (n = 32) | 0.552 | 0.560 |
| context tokens | 5,460 | 5,998 |
| sources | 9.72 | 9.72 |

The drop in cut paragraphs is significant (p 0.001). The labelled paragraphs hardly change: one
question of 32. The gain is in the rest of the context, which the labels do not cover.

Answers (Gemini, `answer-v2`, judge `openai/gpt-oss-120b`; runs `ctx-ref-dev` and
`ctx-complete-dev`, compared on the same questions):

| metric | n | off | on | difference | p | better / worse |
|---|---|---|---|---|---|---|
| answer correctness | 43 | 0.325 | 0.290 | −0.035 [−0.078, +0.005] | 0.11 | 8 / 14 |
| false abstention | 43 | 0.163 | 0.233 | +0.070 [0.000, +0.163] | 0.24 | 0 / 3 |
| faithfulness | 31 | 1.000 | 1.000 | 0 | 1.00 | 0 / 0 |
| citation precision | 31 | 0.978 | 1.000 | +0.022 | 0.49 | 2 / 0 |
| correct abstention | 12 | 0.917 | 0.917 | 0 | 1.00 | 0 / 0 |

With the completion on, the question of the context gets the four conditions, each cited.

**Reading.** The acceptance rule is met: fewer cut paragraphs and no significant loss. It is not
enough to enable it. The rule cannot tell "harmless" from "too few questions to see the harm",
and here correctness and abstention both move the wrong way. In the three new
abstentions, the answer without completion already said that the sources do not settle the matter,
so they may be chance: a small change in the prompt tips an answer that was on the edge. One run
of each variant cannot tell that from a real effect.

## Consequences

- `complete_paragraphs` stays `false` in `configs/generation.yaml`. The candidate is
  `configs/experiments/generation-complete-paragraphs.yaml`.
- The repeat (last section) confirmed it stays off, so answers that need a long paragraph can still
  miss a condition, as in the question of the context.
- Paragraphs still cut with the option on (0.98 per question) are longer than the maximum or did
  not fit in the tokens left over.

## Repeat, planned before running it

Both variants are asked again, generator and judge, with a cache of their own, on the 23 dev
questions whose answer or sources differ between the two runs. The other 20 got the same context,
so their difference is zero. Each question gets the mean of its two runs per variant.

- **Noise:** the change between the two runs of the same variant.
- **Enable** if, over the 43 questions, the mean loss in correctness is at most 0.02, false
  abstentions rise by at most one question on average, and no metric gets significantly worse.
- **Otherwise** it stays off.

The 23 questions were picked because they changed, not because of their score, so the choice does
not favour either variant.

## Outcome of the repeat (2026-12-30)

Runs `ctx-ref-dev-r2` and `ctx-complete-dev-r2`, 23 questions each, no errors. Mean of the two runs
per question, over the 43 questions:

| metric | n | off | on | difference | p | better / worse |
|---|---|---|---|---|---|---|
| answer correctness | 43 | 0.309 | 0.289 | −0.020 [−0.051, +0.007] | 0.22 | 11 / 11 |
| false abstention | 43 | 0.174 | 0.244 | +0.070 [+0.012, +0.151] | 0.14 | 0 / 4 |
| faithfulness | 31 | 0.996 | 0.987 | −0.009 | 0.75 | 1 / 2 |
| citation precision | 31 | 0.977 | 0.985 | +0.008 | 0.66 | 4 / 2 |

**It stays off.** False abstentions rise by three questions on average, and the limit was one. The
loss in correctness is 0.0204, just over the limit of 0.02. No difference is significant.

- **Correctness is mostly noise.** Asked twice, the same variant changes by 0.11 to 0.13 per question
  on average, although the temperature is 0. The first difference (−0.035) is within that.
- **The extra abstentions repeat.** q-3.2 (ESMA) and q-14.1 (CNMV) are abstained in both runs with
  the completion and in neither without it. It is the reason to keep it off, although with four
  questions it is a hint and not proof.

A next attempt could change the prompt, so that the model still says what the sources do settle,
or complete only the best sources. Either needs its own measurement.
