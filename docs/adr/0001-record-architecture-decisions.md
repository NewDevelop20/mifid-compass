# ADR 0001 — Record architecture decisions

- **Status:** accepted
- **Date:** 2026-11-04

## Context

MiFID Compass makes several non-obvious trade-offs (chunking strategy, embedding model,
evaluation split, versioning of consolidated texts). They need to be explainable to
reviewers and revisitable as evaluation results come in.

## Decision

Each significant decision is recorded as a short ADR in `docs/adr/NNNN-title.md` with the
sections *Context*, *Decision*, *Consequences*. ADRs are immutable once accepted; a change
of mind is a new ADR that supersedes the old one.

## Consequences

- Design rationale lives next to the code and is versioned with it.
- Ablation results in `eval/reports/` can be referenced from the ADR they justify.

## Revision (2026-12-28): how a record changes

In practice, the records were not left untouched, and that proved useful. The rule is now:

- the original context and decision are not rewritten;
- new measurements and changes that keep the decision are added at the end, in a section with a date;
- a decision that is reversed gets a new ADR, and the old one points to it.

The index of all the records is `docs/adr/README.md`.
