# ADR 0009 — Cross-reference graph and context expansion

- **Status:** accepted
- **Date:** 2026-11-05

## Context

Provisions refer to each other:

- Article 24(4) of MiFID II is specified by Article 50 of the Delegated Regulation.
- Article 62 of the Delegated Regulation refers back to Article 25(6) of MiFID II.
- A Q&A answer cites the articles it interprets.

A question often matches one of these texts and needs the other one too. Semantic search
finds the first; the second may not be similar to the question at all. The golden labels
show it: a Q&A answer typically cites two or three provisions, and the plain ranking
recovers about 40 % of them in its top 10.

## Decision

**The graph.** `retrieval/graph.py` builds, from data/processed, a graph from each unit to
the units of the corpus it cites. It is saved as JSON in data/index/reference_graph.json
with `python -m mifid_compass.retrieval.graph`.

- **Citations in the paragraphs.** They are resolved by the shared extractor (`mifid_compass.references`, the
  same one used for the golden labels and the query lookup). Inside an act, a bare
  "Article 16(3)" or "Article 24 of this Directive" resolves to the act itself
  (`default_act`). In Q&As and guidelines, a citation without an act is ambiguous and is
  ignored.
- **Paragraph links.** Only the BOE text of Ley 6/2023 has them: 746 links, mostly to
  other laws. A link counts when its text names an article and its BOE / DOUE id is an
  act of the corpus. The act is recognised from the "number/year" in the texts of the
  links to the same id.
- **Filters.** Edges to units outside the corpus and self-loops are dropped.
- **Result.** 892 units with references, 2,764 edges.

**Expansion.** After retrieval (strategy, then the provisions cited in the query), the units
cited by the first `seeds` result units are inserted right after those seeds, at most
`max_added` units. A cited unit already present lower in the results is moved up
(`promote`). Otherwise it is fetched from the collection, one chunk per unit. A held-out
unit can never be added to an evaluation index, because targets come from the collection,
not from the documents.

**Configuration** (`expansion` in configs/retrieval.yaml): enabled, `seeds: 5`,
`max_added: 5`, `promote: true`, `insert: after_seeds`.

## Results (dev, 45 items)

The reference is hybrid `layer_rrf` with the query-citation lookup: MRR 0,547, R@10
0,420.

| expansion | MRR | R@10 | vs reference (ADR 0006) |
|---|---|---|---|
| 3 × 3, no promotion | 0,546 | 0,419 | no difference |
| 5 × 5, no promotion | 0,544 | 0,413 | reject: MRR −0,003, p 0,023 |
| 10 × 5, no promotion | 0,543 | 0,420 | reject: MRR −0,004, p 0,003 |
| 3 × 3, promotion | 0,554 | 0,496 | accept: R@10 +0,076 (8 / 0 / 37), p 0,006 |
| **5 × 5, promotion** | 0,548 | **0,515** | **accept: R@10 +0,094 (10 / 0 / 35), p 0,002** |

**Without promotion, the expansion does nothing useful.** The cited units are almost always
somewhere in the 50 results already, so "add only what is missing" adds units that are
not relevant. Each insertion then pushes the first relevant hit down one place, which is
the small but consistent MRR loss.

**With promotion, the graph moves the cited provisions into the top 10.** Recall@10 rises by
about 0,09 with no item worse. MRR does not move, because the seeds stay in front.

## Consequences

- The default pipeline is now: hybrid `layer_rrf`, then cited provisions on top, then
  graph expansion 5 × 5 with promotion. Its dev run,
  `structural-hybrid-layer_rrf+cited+graph5x5-promote-consolidated-dev`, is the new
  reference row. Its added cost is one scroll per added unit, a few milliseconds.
- The graph is a build artifact in data/index/, like the index. It must be rebuilt after
  re-parsing, and retrieval refuses to start without it when expansion is enabled.
- Recall@10 measures whether the labelled provisions reach the context, which is what the
  graph is for. Whether the generator uses them well is a Phase 6 question.
- Recitals are edges too (a Q&A citing "Recital 79"). They are kept: the golden set
  labels recitals, and they explain the article's intent.
