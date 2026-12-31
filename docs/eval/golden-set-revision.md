# Golden set revision (2026-12-22)

Two open items of the evaluation closed before Phase 8. Decisions: ADR 0005 (revision).
No item moves between dev and test.

## What changed

- **Cross leakage CNMV → ESMA.** CNMV q-11.5, q-11.7, q-11.14, q-11.18, q-12.4 and q-15.2 are
  now in `excluded_only` of `eval/golden/holdout.yaml`: they leave the index, and the
  leakage guard rejects a collection that still has them.
- **Labels on MiFID II art. 27(3) and 27(6).** Directive (EU) 2024/790 rewrote the first and
  deleted the second. The five labels on them are removed (q-1.8, q-1.17, q-1.21, q-1.24).
  q-1.21 and q-1.24 are left without labels, so they are no longer evaluated.
- **The other flagged labels stay** (12 in `eval/reports/label_validation_consolidated.txt`).
  The metrics are computed per article, and those articles still exist.

| | Before | After |
|---|---|---|
| Relevant units | 175 | 170 |
| Evaluated items, dev | 45 | 43 |
| Evaluated items, test | 23 | 23 |

## Effect on the published numbers

**Phase 6, `answer-v1` → `answer-v2`.** Recomputed from the committed reports by dropping
items, without new runs (paired permutation test, 20,000 resamples):

| Items | n | Correctness | Undue abstention |
|---|---|---|---|
| dev, as published | 45 | 0.220 → 0.301 (p 0.001) | 0.511 → 0.178 (p < 0.001) |
| dev, without q-1.21 and q-1.24 | 43 | 0.230 → 0.311 (p 0.003) | 0.488 → 0.163 (p < 0.001) |
| dev, also without the 7 leaked ESMA questions | 36 | 0.206 → 0.284 (p 0.007) | 0.556 → 0.194 (p < 0.001) |
| test, as published | 23 | 0.207 → 0.285 (p 0.046) | 0.478 → 0.174 (p 0.016) |

- The conclusion holds: `answer-v2` stays.
- The seven leaked ESMA questions (q-3.13, q-5.2, q-9.17, q-9.23, q-9.24, q-9.29, q-15.1) are
  all in dev. In five of them the leaked CNMV unit was in the context.
- The p-values differ slightly from `eval.compare` (1,000 resamples).

**Phase 4.** The CNMV Q&As are never labels, so the leak could not add hits; it only took
slots in the ranking. The per-item reports are not committed, so the effect of the label
change has not been recomputed. Dev is run again below.

**Test is not run again.** It is run once per phase (ADR 0006). No leaked pair is in test,
and answer correctness and abstention do not use the labels. Two caveats remain:
- q-1.8 loses two labels, which can move the test retrieval metrics by at most one item in 23;
- some test answers had one of the excluded CNMV units in their context.

The next test run, at the end of a later phase, will use the revised set.

## Dev after the revision (2026-12-22, n = 43)

Run on the laptop with the rebuilt index. No quota or judge errors, and no excluded CNMV unit
in any generation context.

| Comparison | Metric | Before → after | 95% CI of the difference | p |
|---|---|---|---|---|
| g2-hybrid-dev → g2-default-dev | MRR | 0.215 → 0.570 | [+0.239, +0.476] | 0.001 |
| | Recall@10 | 0.289 → 0.512 | [+0.132, +0.326] | 0.001 |
| g2-gen-v1-dev → g2-gen-v2-dev | Correctness | 0.208 → 0.325 | [+0.061, +0.184] | 0.001 |
| | Undue abstention | 0.535 → 0.163 | [-0.512, -0.233] | 0.001 |

- Both decisions are confirmed: the final retrieval configuration and `answer-v2` (ACCEPT in
  `eval.compare`). Faithfulness and citation precision show no significant difference.
- The per-item retrieval reports stay on the laptop, so the retrieval comparisons are copied
  from its output.
- **Chunking alone makes no difference.** g2-fixed-dev → g2-hybrid-dev (same baseline strategy):
  MRR 0.212 → 0.215 (p 0.942), Recall@10 0.271 → 0.289 (p 0.702), NO DIFFERENCE. The gain over
  the baseline comes from the layered strategy, the cited provisions and the graph expansion.
- **Generator.** The runs request `gemini-2.5-flash`. Google documents that this name is
  routed to `gemini-3.5-flash-lite` since 2026-12-01
  ([deprecations](https://aistudio.google.com/docs/deprecations?hl=en)), and its native
  endpoint reported that model on 2026-12-22. The OpenAI-compatible endpoint used by the
  project returns only the requested name, so for the runs of 18 to 22 December this is an
  inference, not a recorded fact.

## Run dev again (PowerShell, from the root of the repository)

Dev rows from before this revision (n = 45) are not comparable with the new ones (n = 43).

```powershell
# 1. index: incremental, it only removes the six excluded Q&As
uv run python -m mifid_compass.index.build
uv run python -m mifid_compass.index.build --chunker fixed

# 2. retrieval on dev (no LLM)
$env:HF_HUB_OFFLINE = "1"
$base = "--strategy", "baseline", "--no-citations", "--no-expansion"
uv run python -m mifid_compass.eval.retrieval --mode hybrid @base --collection mifid_compass_fixed --label g2-fixed-dev
uv run python -m mifid_compass.eval.retrieval --mode dense @base --label g2-dense-dev
uv run python -m mifid_compass.eval.retrieval --mode hybrid @base --label g2-hybrid-dev
uv run python -m mifid_compass.eval.retrieval --mode hybrid --no-citations --no-expansion --label g2-layers-dev
uv run python -m mifid_compass.eval.retrieval --mode hybrid --no-expansion --label g2-citations-dev
uv run python -m mifid_compass.eval.retrieval --mode hybrid --label g2-default-dev
uv run python -m mifid_compass.eval.retrieval --mode hybrid --questions es --label g2-default-es-dev

# 3. generation on dev (Gemini + Groq). Unchanged prompts come from the cache.
#    Exit code 3 = daily quota: run the same command again the next day.
uv run python -m mifid_compass.eval.generation --label g2-gen-v2-dev
uv run python -m mifid_compass.eval.generation --label g2-gen-v1-dev `
  --generation-config configs/experiments/generation-prompt-v1.yaml
```
