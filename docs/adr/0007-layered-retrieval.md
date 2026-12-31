# ADR 0007 — Layered retrieval: per-layer RRF

- **Status:** accepted
- **Date:** 2026-11-05

## Context

The answer generator needs two kinds of text in its context:

- **Norms to cite:** MiFID II, MiFIR, the delegated acts and the Spanish Ley 6/2023. An
  answer about investor protection has to rest on an article.
- **Supervisory texts to interpret them:** ESMA guidelines and ESMA / CNMV Q&As. They say
  how the supervisor reads the article, which is often what the user actually asks.

In a single ranking the two kinds compete, and they don't compete on equal terms. A Q&A is
written as a question, often the same question the user asks, so it is closer to the query
than an article written in legislative language. On the dev split, the plain search puts
5,5 Q&As or guidelines in the top 10 with dense search and 6,4 with hybrid search. 4 % and
11 % of the questions get no norm at all in their top 10.

## Options

Both options use the layer groups of `configs/retrieval.yaml`:

- **norms:** `level_1`, `level_2`, `national`.
- **supervision:** `level_3_guidelines`, `level_3_qa`.

They count distinct units, not chunks, and are implemented in `retrieval/layered.py`.

- **`quota`:** one search of 50 chunks. In the first 10 units, each group gets at least its
  minimum (6 norms, 4 supervision); otherwise the score order is kept. A group short of
  candidates is topped up with a search filtered to its layers.
- **`layer_rrf`:** one search per group (50 chunks each, filtered to its layers), fused by
  weighted Reciprocal Rank Fusion over unit ranks: score = Σ w_g / (60 + rank_g), with
  equal weights.

## Results (dev, 45 items, consolidated index, structural chunks)

| run | MRR | R@10 | norms / supervision in top 10 | p50 latency |
|---|---|---|---|---|
| dense baseline | 0,237 [0,16-0,33] | 0,365 [0,27-0,47] | 4,5 / 5,5 | 273 ms |
| dense quota | 0,248 [0,17-0,34] | 0,417 [0,32-0,53] | 6 / 4 | 325 ms |
| dense layer_rrf | 0,409 [0,29-0,54] | 0,394 [0,29-0,50] | 5 / 5 | 357 ms |
| hybrid baseline | 0,204 [0,14-0,29] | 0,298 [0,20-0,41] | 3,6 / 6,4 | 304 ms |
| hybrid quota | 0,219 [0,16-0,30] | 0,417 [0,31-0,53] | 6 / 4 | 321 ms |
| **hybrid layer_rrf** | **0,452 [0,33-0,58]** | 0,402 [0,30-0,51] | 5 / 5 | 529 ms |

Paired comparisons (`eval.compare`, ADR 0006) against the baseline of the same mode:

| comparison | ΔMRR | ΔR@10 | verdict |
|---|---|---|---|
| dense: quota | +0,011 (p 0,004) | +0,052 (p 0,043) | accept |
| dense: layer_rrf | +0,172 (p 0,001) | +0,030 (n.s.) | accept |
| hybrid: quota | +0,016 (p 0,004) | +0,119 (p 0,001) | accept |
| hybrid: layer_rrf | +0,248 (p 0,001) | +0,104 (p 0,033) | accept |
| hybrid layer_rrf vs dense quota | +0,204 (p 0,001) | −0,015 (n.s.) | accept |
| hybrid vs dense, both layer_rrf | +0,043 (n.s.) | +0,007 (n.s.) | no difference |

## Decision

**`layer_rrf` is the default strategy** (`strategy: layer_rrf`). It is used with hybrid
search, the product's mode: dense and hybrid do not differ significantly under
`layer_rrf`, and hybrid keeps the exact-term matching that sparse vectors add for article
numbers and defined terms. `quota` stays available as an alternative when a fixed
composition is wanted.

**The reason is the product, not the metric.** Layered retrieval is justified because the
generator must be able to cite a norm *and* interpret it with the supervisor's reading. The
plain ranking does not guarantee either: 11 % of the hybrid top-10 lists had no norm. With
`layer_rrf` every list has both, roughly half and half, and each layer competes only with
itself, so a Q&A close to the query can no longer push all the articles out.

The metric gains confirm the change does not hurt; they are not its justification, and
they partly measure the same mechanism. The golden labels are almost all norms (2 of 175
point to ESMA guidelines, none to Q&As), so any strategy that moves Q&As out of the top
positions raises MRR mechanically. Under `layer_rrf` the first unit is often the best norm,
which explains most of the jump from 0,20 to 0,45. The metric does not score the
supervisory half of the context at all. Whether that half helps the answer will be
measured with the generation evaluation (Phase 6), not here.

Why `layer_rrf` rather than `quota`:

- With the same composition (about half and half) it ranks the best norm higher: MRR
  0,45 against 0,22, because RRF alternates the groups from rank 1, while the quota only
  forces norms in once the free slots run out.
- It has fewer arbitrary parameters: two weights instead of a quota per group and a `k`
  it applies to.
- Its recall@10 is not significantly different from the quota's.

## Consequences

- Latency rises from about 300 ms to about 530 ms per query (p50) on CPU, because hybrid
  search runs once per group: two dense and two sparse searches. It is acceptable for an
  interactive assistant.
- Half of the top 10 is now supervisory text even for purely normative questions. If
  generation shows this crowds the context, the weights (`layer_rrf.weights`) are the knob.
  A weight of 0,7 for supervision still keeps both groups present.
- All later Phase 4 measurements (reranking, query rewriting) start from this
  configuration. Its run on dev is the new reference row:
  `structural-hybrid-layer_rrf-consolidated-dev`.
- Same caveat as the Phase 4 reference rows: the golden-label decisions after the
  consolidation and the `excluded_only` exclusions (ADR 0005) are still pending. If they
  change, the rows are run again.
