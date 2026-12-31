# ADR 0003 — Layout-aware PDF parsing with PyMuPDF

- **Status:** accepted
- **Date:** 2026-11-04

## Context

Level 3 sources (ESMA guidelines, ESMA Q&As, CNMV FAQ) are PDFs. Plain text extraction
mixes footnotes into sentences ("target market11"), keeps running headers and tables of
contents, interleaves two-column definition tables and loses the signals that carry the
structure: bold headings, italic questions, font sizes, paragraph numbers at the margin.

ML document converters (e.g. docling) handle arbitrary layouts but are heavy (model
downloads, slow CPU inference) and their output still needs source-specific rules to map
ESMA paragraph numbers or Q&A ids to citations.

## Decision

- Use **PyMuPDF** span-level output (`ingest/pdf_layout.py`) and remove noise by layout:
  spans smaller than body text (footnotes, superscript markers, footers), page numbers in
  margins, table-of-contents pages (dot leaders). Merge lines sharing a baseline, reflow
  two-column regions row by row, and rebuild paragraphs from vertical gaps.
- Keep **source-specific parsers** on top of that layer, emitting the shared
  `LegalDocument` schema:
  - `pdf_guidelines.py`: one unit per heading; ESMA's document-wide paragraph numbers
    become refs, so chunks cite `¶19-21`.
  - `pdf_qa.py`: one unit per question-answer pair with profiles for ESMA
    (`Q&A 2.5`) and CNMV (`P&R 3.4`); each unit keeps its own "last update" date.
- `ingest/parse.py` dispatches by the `parser` field of `data/manifest.yaml`.

## Consequences

- Verified completeness on the real documents: guidelines paragraphs 1-112 (suitability)
  and 1-96 (product governance) with no gaps or duplicates; 151 ESMA Q&As; 105 CNMV Q&As
  (+15 questions marked *Eliminada*, intentionally skipped).
- Rules are tuned to these publishers' templates; a new template (or an ESMA layout change)
  needs a new profile. Tests with synthetic PDFs pin the expected behaviour.
- Known limitations: data tables inside answers are flattened to text; two rows of the
  suitability "Legislative references" table are merged; the ESMA Q&A PDF is frozen at
  2023-12-31 (later Q&As only exist in ESMA's online Q&A tool).
