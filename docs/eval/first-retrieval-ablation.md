# First retrieval ablation (2026-11-04)

Golden set: 69 reviewed items (40 ESMA35-43-349 + 29 CNMV), 68 with relevant units;
metrics at unit level (`(act, unit_id)`, language versions of an act merged, chunks
de-duplicated by parent). Collections built with the holdout and `--scope core`
(12 documents). Embeddings: bge-m3 dense + sparse on CPU. Raw table:
[`eval/reports/retrieval_ablation.md`](../../eval/reports/retrieval_ablation.md).

| label | chunker | mode | questions | n | R@5 | R@10 | MRR | nDCG@10 | hit@10 |
|---|---|---|---|---|---|---|---|---|---|
| structural-dense | structural | dense | original | 68 | 0.222 | **0.393** | **0.238** | **0.234** | **0.618** |
| structural-sparse | structural | sparse | original | 68 | 0.183 | 0.290 | 0.182 | 0.173 | 0.500 |
| structural-hybrid | structural | hybrid | original | 68 | 0.234 | 0.330 | 0.210 | 0.200 | 0.574 |
| fixed-hybrid | fixed (400 tok, overlap 50) | hybrid | original | 68 | 0.143 | 0.273 | 0.207 | 0.171 | — |
| structural-dense-es | structural | dense | ES (`question_es`) | 68 | 0.237 | 0.392 | 0.228 | 0.235 | — |

> **Update (2026-12-22).** These are means without a paired test. On the revised dev set,
> structural and fixed-size chunks show no significant difference (ADR 0002,
> [`golden-set-revision.md`](golden-set-revision.md)).

## 1. The main effect: other Q&As compete with the legal provisions

In 45 of 68 questions the first result is another (non-held-out) ESMA or CNMV Q&A, and Q&As
fill about half of the top-10 slots (structural-dense). The labels are legal provisions
only, so these hits never count, although many are on exactly the same topic (e.g. for
"How should the RTS 27 and RTS 28 reports be made available?" the top 5 are five other
best-execution Q&As). hit@1 is only 0.074.

Diagnostic run (not in the table): the same queries restricted to the legal layers
(`layers = level_1, level_2, national, level_3_guidelines`):

| structural | MRR | hit@1 | hit@10 | R@10 | nDCG@10 |
|---|---|---|---|---|---|
| dense, whole index | 0.238 | 0.074 | 0.618 | 0.393 | 0.234 |
| dense, legal layers only | 0.442 | 0.294 | 0.779 | 0.556 | 0.404 |
| hybrid, legal layers only | **0.462** | **0.309** | 0.779 | 0.549 | **0.412** |

The provisions are found well (MRR ×1.9) once they do not compete with Q&A-shaped text.
This is a retrieval-design question, not a quality bug: Q&As are useful context for the
answer, but the citation the user needs is the provision. Options for Phase 4: retrieve per
layer (provisions + Q&As as separate lists), or let the reranker score provisions against
the question.

## 2. Chunking

Structural beats fixed-size windows in hybrid mode on every rank-sensitive metric
(R@5 0.234 vs 0.143, R@10 0.330 vs 0.273, nDCG@10 0.200 vs 0.171) with a similar MRR
(0.210 vs 0.207). Fixed windows mix the end of one article with the start of the next,
and their unit is the article where the window *starts*, so a correct passage often maps
to the wrong unit. The structural index is also larger (2,962 children vs 1,837 windows)
but each child stays inside one unit.

## 3. Search mode

On the whole index, dense > hybrid > sparse (MRR 0.238 / 0.210 / 0.182). Sparse is weakest
for the CNMV questions (R@10 0.187 vs 0.328 dense): learned lexical weights do not bridge
Spanish questions and English provisions. RRF fusion lets sparse pull more Q&As into the
top-10 (they share the vocabulary of the question), which is why hybrid drops below
dense on R@10. Restricted to legal provisions (section 1), hybrid is the best mode (MRR
0.462 vs 0.442, hit@1 0.309 vs 0.294), consistent with ADR 0004: the lexical signal helps
on provisions, it hurts when it amplifies the Q&A competition.

## 4. The 5 worst items (structural-dense)

| item | relevant | first hit (dense / hybrid) | why it fails |
|---|---|---|---|
| ESMA 15.1 — meaning of "ongoing relationship" | DD art. 11, DR art. 50 | none / none | Definitional, transversal term: no provision is "about" it; the labels are a manual judgement. Top results: another Q&A, DR art. 2 and MiFID art. 4 (definitions) — reasonable, but unlabelled. |
| CNMV 9.7 — must shares disclose bail-in risk? | DR art. 48 | none / none | The answer quotes art. 48(2)(a) but the question only says "bail-in": the embedding goes to resolution/BRRD-like text (MiFID art. 11, a CNMV Q&A). Vocabulary gap between question and provision. |
| ESMA 8.8 — flexibility of the agreement under Article 62(2) of the Delegated Regulation | DR art. 62 | none / 31 | The question **cites the article literally** and dense still misses it; sparse only gets it to rank 31. Embeddings do not encode article numbers: a case for parsing citations in the query and looking the unit up directly (cross-reference / metadata filter). |
| ESMA 1.1 — "reasonable steps" vs "sufficient steps" | MiFID art. 27, DR art. 64, Ley art. 218 | none / 10 | "Steps" and "client" pull suitability provisions (DR art. 54/56); "best execution" never appears in the question. |
| ESMA 1.8 — how to publish the RTS 27/28 reports | MiFID art. 27, Ley art. 221 | none / 18 | RTS 27/28 are not in the corpus; the top 5 are five other best-execution Q&As (the Q&A competition of section 1). |

Ten items have no labelled unit in the top 50 with dense (q-1.1, 1.8, 8.8, 12.6, 15.1 of
ESMA; 8.1, 9.7, 16.2, 22.2, 23.1 of CNMV); 6 of them are found by hybrid deeper in the list
(ranks 8 to 31).

## 5. Spanish vs English questions

In the original runs language and source are confounded (all English questions are ESMA,
all Spanish ones CNMV), so the gap there (R@10 0.442 EN vs 0.328 ES) is not a language
effect. The `--questions es` run asks the same 39 ESMA questions in Spanish:

| ESMA, same 39 items, dense | EN | ES | Δ |
|---|---|---|---|
| hit@5 | 0.538 | 0.513 | −0.026 |
| hit@10 | 0.718 | 0.667 | −0.051 |
| R@10 | 0.442 | 0.440 | −0.002 |
| MRR | 0.280 | 0.263 | −0.017 |
| nDCG@10 | 0.273 | 0.276 | +0.003 |

Per item, the Spanish question ranks the first hit lower in 18 items, higher in 9, equal in
12. The aggregate recall barely moves because Spanish questions are drawn to Spanish
documents: Ley 6/2023 units in the ESMA top-10 go from 3 (EN) to 31 (ES), and they are
labelled relevant. So the drop is real but small (MRR −6 %, hit@10 −7 %), and part of it is
masked by the Spanish-language equivalents.

**For Phase 4:** the evidence for query translation is modest. bge-m3 is already
cross-lingual; translating ES → EN would mainly recover the ~5 points of hit@10 on English
sources, while risking the Ley 6/2023 hits. A bilingual query (search with both the
original and the translation and fuse) is the variant worth measuring, together with the
per-layer retrieval of section 1, which has a much larger expected effect.
