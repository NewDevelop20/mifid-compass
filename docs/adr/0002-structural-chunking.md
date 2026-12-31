# ADR 0002 — Structural, parent-child chunking

- **Status:** accepted
- **Date:** 2026-11-04

## Context

Legal texts are cited at article/paragraph level ("art. 204.1"), paragraphs refer to each
other ("lo dispuesto en el apartado anterior") and articles range from one line to
several thousand tokens. Fixed-size windows cut across paragraphs, mix unrelated articles
in one chunk and make precise citations impossible.

## Decision

- Chunk on the normalised `LegalDocument` produced by every parser, so the strategy is
  source-independent.
- **Parent** = one whole legal unit (article, provision, preamble part), passed to the LLM.
- **Children** = consecutive top-level paragraphs (*apartados*) of the unit, packed greedily
  up to `max_tokens` (default 400) and at least `min_tokens` (default 120). An apartado is
  only split when it alone exceeds the budget: first on paragraphs, then sentences, then
  words. Undersized trailing pieces are folded into their predecessor.
- Every child is prefixed with a contextual header
  `document > title > chapter > section > unit heading`.
- Each child carries a citation (`Art. 204.2-3`), its paragraph refs and filterable
  metadata (layer, language, unit kind, version date).
- A structure-blind `fixed_size_chunks` baseline is kept for the ablation table.

## Consequences

- Retrieval matches small, focused children; generation sees the full article.
- On Ley 6/2023 (398 units): 869 children, p50 = 222 and max = 400 tokens (approximate
  counter, 4 chars/token; to be replaced by the bge-m3 tokenizer in the index module).
- Header text is embedded with every child, which slightly dilutes very short children;
  the ablation (structural vs. fixed-size) will quantify the net effect.

## Measured effect (2026-12-22)

On dev (43 questions, revised golden set, hybrid search, baseline strategy), structural and
fixed-size chunks are not significantly different: MRR 0.215 against 0.212 (p 0.942) and
Recall@10 0.289 against 0.271 (p 0.702). The Phase 3 advantage (68 questions, original texts)
was a difference of means without a paired test.

The decision stands for the reasons in the context, not for a retrieval gain: a chunk stays
inside one legal unit and carries its citation, and the parent unit can be retrieved. The
retrieval gain of the final configuration comes from the layered strategy (ADR 0007), the
lookup of cited provisions and the reference graph (ADR 0009), all measured on structural
chunks only. Details: `docs/eval/golden-set-revision.md`.

## Revision (2026-12-28): the model reads the children, not the parent

The decision above says that the whole unit is passed to the LLM. Since ADR 0010 the default is
`context.mode: children`: the model gets the retrieved children of each unit, grouped under one
source. Whole articles use up the context budget (Article 25 of MiFID II alone takes a large part of
the 8,000 tokens). `parents` is still available and has not been measured.

The cost is that a paragraph longer than a chunk can reach the model incomplete. This happens in
one of the public examples, the question on execution without an appropriateness test.
