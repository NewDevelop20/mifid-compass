# ADR 0022 — Index the consolidated texts, at a fixed date

- **Status:** accepted
- **Date:** 2026-12-28 (records a decision applied on 2026-11-05)

## Context

The EU acts have been amended since they were published. The Official Journal version of MiFID II
is from 2014, and an answer that cites it can rest on a repealed paragraph. EUR-Lex publishes
consolidated versions, but they have no recitals, no legal value, and cannot be downloaded
automatically.

## Decision

- **The consolidated version is indexed**, with its date in `version_date` and its CELEX number in
  `data/manifest.yaml`. Each act keeps its `doc_id`, so the golden labels stay valid.
- **Recitals come from the original text** (`recitals_from`), kept in `sources/original/`.
- **Deleted paragraphs are not indexed.** Their numbers stay in `amendment_notes`. Inserted articles
  get their own id ("Article 16a" is `art-16a`).
- **Only one version is indexed.** A new one is exported by hand, and the manifest is updated.

## Alternatives considered

- **Keep the original texts:** simpler, but it would cite law that is no longer in force.
- **Index every version and filter by date:** it would answer "what did the rule say in 2020?", which
  v1 does not cover, and near-identical copies would compete in the ranking.

## Measured effect

- No significant difference in retrieval against the original texts, in any of the four
  configurations compared. The change was made because the texts are the law in force, not for a gain.
- Embeddings are cached by content, so only 630 of the 3,100 chunks were computed again.
- Five golden labels pointed to paragraphs that were rewritten or deleted, and were removed
  (ADR 0005, revision).

## Consequences

- The answers are right for the indexed date only. Nothing warns that a newer version exists.
- Only the versions published in the Official Journal are authentic. The demo says so.
