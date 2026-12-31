# Bilingual query (Phase 4, step 8B)

**Question.** Does searching with the ES↔EN translation of the question too, and fusing
both rankings with RRF, improve retrieval of Spanish questions?

**Setup.**

- **Questions:** the dev split (45 items) with `--questions es`: the CNMV questions in the
  original, the ESMA questions in their reviewed Spanish rendering (`question_es`).
- **Pipeline:** the Phase 4 default: hybrid `layer_rrf`, cited-provision lookup, reference
  graph 5 × 5 with promotion.
- **Translation:** `qwen2.5:7b-instruct` through Ollama (`mifid_compass.llm`), temperature
  0. It is cached in `data/cache/translations.json`, so the run can be reproduced without
  the LLM.
- **Fusion:** RRF of the two unit rankings at act level, with equal weights, so
  `mifid2-es:art-25` and `mifid2-en:art-25` count as one provision.

## Results

| run | MRR | R@10 | p50 / p95 latency |
|---|---|---|---|
| Spanish question only | 0,556 | 0,467 | 0,7 / 0,9 s |
| + English translation, RRF | 0,534 | 0,494 | 10,3 / 20,8 s |

Paired (`eval.compare`): MRR −0,022, 95 % CI [−0,084, +0,032], p 0,50, with 13 items
better, 6 worse and 26 tied. R@10 +0,028, CI [−0,048, +0,113], p 0,56, with 8 better,
6 worse and 31 tied. **No significant difference** under ADR 0006.

By source, the translation helps the ESMA items a little in R@10 (0,558 → 0,615): their
labels are in English acts, and the Spanish text is itself a translation. It slightly
hurts their MRR (0,697 → 0,650). On the CNMV items it changes almost nothing, because their
answers mostly cite the Spanish law.

## Decision

- **Disabled by default** (`bilingual.enabled: false`). Each query adds an LLM call,
  10 s on CPU, for no measurable gain. bge-m3 is already multilingual, and the cited-provision
  lookup and the reference graph already bring in the English acts a Spanish question
  points to.
- **The code stays.** The LLM layer has a protocol, an Ollama implementation and a fake for
  tests; the translator and the act-level fusion remain behind the flag (`--bilingual`).
  It is worth measuring again if the golden set grows in Spanish questions, or with a
  faster hosted model.
