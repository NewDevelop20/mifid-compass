# ADR 0020 — A public repository with clean history and no CNMV text

- **Status:** proposed; the copy is prepared and checked, not published
- **Date:** 2026-12-28

## Context

The repository was private while it was built. To publish it, two things matter:

- The CNMV publishes its Q&As without a reuse licence. Their text is in 29 golden items, in the
  per-item reports, in the LLM cache and in many commits. EUR-Lex, BOE and ESMA do allow reuse.
- The working notes describe the author's computer and private work sessions.

## Decision

- **A new repository that starts with one commit**, made from a generated folder.
- **CNMV golden items keep their labels, not their text.** The file has the id, the relevant
  provisions, the notes and a SHA-256 of the question and answer. The evaluation commands read
  the text from the CNMV document (`eval.withheld`), which `ingest.download` gets from the CNMV.
  If the CNMV changed a Q&A, the hash does not match and the command warns.
- **Reports keep every number.** The free text of an item is masked if the item comes from the CNMV,
  cites it or shares a passage with it. The LLM cache and the judge samples are left out.
- **The check decides, not the list of files.** The copy is refused if any text file shares 12 words
  in a row with the CNMV document, unless another public source has the same words, or if it
  has a private path, link or address.
- **Test sentences with CNMV citations are invented.** Only the form of the citation matters.

## Alternatives considered

- **Rewrite the history** (`git filter-repo`): the text is in many files and commits, and a mistake
  would be public for good. The private repository keeps the real history.
- **Remove the CNMV items from the golden set:** the published metrics could not be reproduced.
- **Quote the CNMV text with attribution:** 29 complete Q&As are more than a quotation.

## Checks (2026-12-28)

- The first check against the complete CNMV document found passages in 13 files: quotes in this
  documentation and in tests, and answers in old reports whose items had no `cited_units`. After the
  fix, the copy passes.
- The 29 golden items rebuilt from the CNMV document are identical to the originals.

## Consequences

- The check finds literal passages. It would not find a paraphrase of the CNMV in an answer that does
  not cite it.

- An evaluation in the public repository needs the documents first (`ingest.download` and
  `ingest.parse`); the CI job already runs both.
- The saved answers cannot be replayed without LLM keys, because the cache is not published.
- The public history does not show how the project grew. The ADRs and reports do.
- After publication there are two repositories. The public one becomes the main one; the private
  one stays as an archive.
