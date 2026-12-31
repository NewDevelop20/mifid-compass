# ADR 0008 — Cross-encoder reranking: implemented, disabled on CPU

- **Status:** accepted
- **Date:** 2026-11-05

## Context

A cross-encoder reads the question and a candidate together, so it can rank more precisely
than comparing two independent embeddings. It is also far more expensive: one forward pass
of a 568M-parameter model per (question, candidate) pair.

`retrieval/rerank.py` implements it directly with transformers
(`AutoModelForSequenceClassification`, with no FlagEmbedding dependency). The model comes
from `MIFID_RERANKER_MODEL` and defaults to BAAI/bge-reranker-v2-m3. Each candidate is
scored on its child text with the contextual header, the same text that was embedded.

The reranker combines with the layered strategy of ADR 0007 in one of two positions
(`rerank.position` in `configs/retrieval.yaml`):

- **`after_fusion`:** rerank the top N of the fused list.
- **`per_layer`:** rerank the top N of each group (norms and supervision) before the RRF
  fusion. N then counts per group, so the cost is 2N pairs.

## Measurements

Dev split (45 items), hybrid `layer_rrf` as the reference (ADR 0007), CPU with 4 threads.
Latency is per query and covers embedding, the searches and the reranking.

| reranking | pairs | MRR | R@10 | p50 / p95 latency | vs layer_rrf (ADR 0006) |
|---|---|---|---|---|---|
| none (reference) | 0 | 0,452 [0,33-0,58] | 0,402 [0,30-0,51] | 0,5 / 0,7 s | — |
| after_fusion, N = 30, 512 tokens | 30 | 0,214 [0,15-0,29] | 0,454 [0,34-0,57] | 21,6 / 24,9 s | **reject**: MRR −0,238, p 0,001 |
| per_layer, N = 15, 512 tokens | 30 | 0,481 [0,36-0,62] | 0,424 [0,31-0,54] | 23,6 / 25,7 s | no difference: MRR +0,029, p 0,47 |
| after_fusion, N = 10, 256 tokens | 10 | 0,286 [0,20-0,39] | 0,402 [0,30-0,51] | 5,1 / 5,3 s | **reject**: MRR −0,166, p 0,001 |
| per_layer, N = 5, 256 tokens | 10 | 0,386 [0,27-0,51] | 0,402 [0,30-0,51] | 5,3 / 6,0 s | no difference: MRR −0,066, p 0,10 |
| per_layer, N = 3, 256 tokens | 6 | 0,384 [0,27-0,52] | 0,402 [0,30-0,51] | 3,3 / 3,7 s | **reject**: MRR −0,068, p 0,016 |

Cost: about 0,65 s per pair at 512 tokens and 0,4 s at 256, on 4 CPU threads. The median
passage is 287 tokens, so 256 already truncates most of them.

## Findings

- **Reranking the fused list undoes the layering.** The cross-encoder also prefers Q&As,
  which are phrased like the question. After it, the top 10 goes back to 4,4 norms and
  5,6 supervisory units, and the best norm loses rank 1: MRR drops by half. This is the
  same competition ADR 0007 removes, now inside the reranker.
- **Reranking each layer keeps the layering.** With N = 15 per group it gives the best
  point estimate of the phase, MRR 0,481, but the gain over `layer_rrf` alone is not
  significant (11 better, 8 worse, 26 ties). It costs about 45 times the latency.
- **Smaller N or shorter inputs make it worse, not just cheaper.** Rescoring only the top
  3–5 of each group with truncated passages reorders the first positions without the
  context the model needs, and MRR falls.

## Decision

- **Reranking stays disabled by default** (`rerank.enabled: false`). On CPU it does not
  pass the acceptance rule of ADR 0006, and at 20–25 s per query it is not acceptable for
  an interactive assistant. No smaller N that I tested restores an acceptable latency
  without a significant or near-significant loss: the cheapest configuration that does not
  significantly hurt still takes 5 s and loses 0,07 of MRR.
- **When it is enabled, it must use `per_layer`.** `after_fusion` is rejected outright.
  The recommended settings are `top_n: 15` per group and `max_length: 512`.
- **On a GPU** the same 30 pairs take well under a second. There the reranker is worth
  measuring again with this configuration, on dev and then on test at the end of the
  phase. The code path and the fake-reranker tests already cover it.

## Consequences

- The default pipeline stays `layer_rrf` with hybrid search, at about 0,5 s per query.
- The `retrieval_ablation.md` table keeps all six rows, with their latency, so the
  trade-off can be revisited without rerunning them.
- In CI, the reranker is tested with a fake scorer and with a stub tokenizer and model;
  the 2,2 GB weights are never downloaded.
