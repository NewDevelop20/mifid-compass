# ADR 0005 — Golden set from held-out supervisory Q&As

- **Status:** accepted
- **Date:** 2026-11-04

## Context

Retrieval and generation need a ground truth that is realistic (questions practitioners
actually ask), citable (it says which provisions answer them) and free from leakage (the
answer must not be in the index being evaluated). ESMA35-43-349 (151 Q&As) and the CNMV
MiFID II FAQ (105 Q&As) provide official questions, official answers and, in most answers,
the articles they rely on. The corpus is static (no new documents will be added), but the
parsers may still be fixed while the evaluation is used to compare configurations.

## Decision

**Deterministic split, stratified by section.** For each holdout source, Q&As are grouped
by section (the Q&A number before the first dot), ordered by
`sha256(f"{seed}:{doc_id}:{unit_id}")` and the first `floor(fraction · n + 0.5)` are held
out (at least `min_per_section` when the section has 2+ Q&As). `random.sample` was ruled
out: its draw depends on the order and the size of the input, so any parser change that
adds or drops a Q&A reshuffles the whole split. With a per-item key, adding one Q&A moves
at most one existing item across the split, and the result is reproducible from the seed
alone. The split is computed once and frozen in `eval/golden/holdout.yaml` (the CLI never
overwrites it without `--force`): 40/151 ESMA and 29/105 CNMV Q&As.

**Exclusion at build time, guard at evaluation time.** `index.build` removes the held-out
units from the parsed documents *before chunking* (whatever the chunker), so neither their
text nor a window overlapping it can be indexed; `--no-holdout` exists only for the demo.
`eval.retrieval` scrolls the collection for any held-out `(doc_id, unit_id)` before
evaluating and aborts if one is found.

**Relevance by act and unit, independent of language.** A relevant unit is
`(act, unit_id)`, where an act groups the language versions of the same text
(`mifid2` = `mifid2-en` + `mifid2-es`, see `acts` in `configs/eval.yaml`). A Spanish
question answered by the English article, or the reverse, is a hit. Paragraphs are kept
in the labels for traceability but metrics are computed per unit.

**Automatic labels, then manual review.** `eval.golden` extracts the citations of the
question and the answer (EN/ES patterns, longest alias of the act; an alias followed by
another act's number, e.g. RTS 28 as "Delegated Regulation (EU) 2017/576", stays
unresolved) and validates every unit against the parsed act. Citations without an act are
left unresolved, except for three case-specific `reference_overrides`. Every item was then
reviewed: provisions the answer applies without citing them, Ley 6/2023 equivalents and
ESMA guideline sections were added with `source: manual`, and `question_es` was written
for the ESMA questions. Reviewed items are never overwritten when the draft is
regenerated. Result: 69 items, 175 relevant units (104 manual).

**Unit-level metrics, de-duplicated by parent.** Hits are child chunks; they are mapped to
`(act, unit_id)` — the parent unit — and de-duplicated in rank order before computing
recall@k, hit@k, nDCG@k (binary relevance, ideal = `min(|rel|, k)`) and MRR, so several
chunks of the same article count once. `eval/golden/out_of_scope.yaml` (12 questions) is
kept for abstention and is not part of the retrieval metrics.

## Consequences

- Every configuration of the ablation is measured on exactly the same questions and labels.
  First ablation (68 items, `docs/eval/first-retrieval-ablation.md`): structural chunking
  scores above fixed-size windows (hybrid R@10 0.330 vs 0.273, without a paired test; no
  significant difference on the revised dev set, ADR 0002); dense is best on the whole index
  (MRR 0.238) and hybrid is best restricted to legal provisions (MRR 0.462).
- The guard caught the index built before the split (69 held-out units still indexed) and
  the incremental rebuild with the holdout removed their 88 children without re-embedding.
- `question_es` makes the language effect measurable on the same items (ESMA questions in
  Spanish: MRR −0.017, hit@10 −0.051), which the original runs cannot separate from the
  source (all English questions are ESMA, all Spanish ones CNMV).
- Known risks:
  - **Cross leakage CNMV → ESMA.** Some CNMV answers reproduce or point to ESMA Q&As
    (they send the reader to a numbered ESMA Q&A). A CNMV Q&A kept
    in the index can thus contain the answer to a held-out ESMA Q&A. The guard cannot see it
    (different document and unit): it must be reviewed by hand.
  - **The 2012 ESMA Q&A in the extended scope.** `esma-qa-mifid-investor-protection-2012`
    (MiFID I) covers some of the same questions as ESMA35-43-349 and is not part of the
    split. Evaluating an index built with `--scope all` would leak near-duplicates, so the
    evaluation is always run on collections built with `--scope core`.
  - **Q&As that cite no article.** Their labels rely on the manual review (one item, BRRD 2
    only, has no relevant unit at all and is used only for generation and abstention). Their
    relevance is a judgement, not an official citation, and Ley 6/2023 equivalents make
    recall stricter than "find the provision the regulator cited".
  - Labels are legal provisions only. Other (non-held) Q&As of the same topic are often the
    best match for a Q&A-shaped question but never count as hits, so the absolute scores are
    pessimistic; comparisons between configurations remain valid.

## Revision (2026-12-22): cross leakage and labels after the consolidation

**Confirmed cross leakage goes to `excluded_only`.** Six CNMV Q&As are excluded from the
index: q-11.5, q-11.7, q-11.14, q-11.18 and q-15.2, which point explicitly to a held-out
ESMA Q&A, and q-12.4, which has no reference but is the only pair above the whole-Q&A
similarity threshold (0.803 with ESMA q-5.2). In the Phase 6 dev run the system cited q-12.4
when answering q-5.2 and scored 0.96 in correctness, against a mean of 0.30.

`apply_holdout` and the leakage guard only read `units`, so filling `excluded_only` alone
had no effect. Both now use `Holdout.excluded_units()`, and `eval.split --force` keeps the
section, which is reviewed by hand.

**Labels on repealed provisions are removed, the rest stay.** MiFID II art. 27(3) was
rewritten and art. 27(6) deleted by Directive (EU) 2024/790, so their five labels go. Two
technical questions on RTS 27/28 (q-1.21, q-1.24) are left without labels and are no longer
evaluated. The other flagged labels are kept because the metrics are per article.

**The Phase 4 and Phase 6 test runs are not repeated.** Effect on the published numbers and
commands to run dev again: `docs/eval/golden-set-revision.md`.

**The index keeps the core/extended split.** Evaluation always runs on `--scope core`; the
extended scope contains the 2012 ESMA Q&A mentioned above.
