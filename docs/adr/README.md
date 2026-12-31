# Architecture decision records

Why the project is built the way it is. Each record has the context, the decision, the alternatives
and, when it could be measured, the effect. Figures are those of the record; some were measured before
the golden set was revised, so they can differ slightly from the tables of the main README.

**With little time, read 0005, 0006, 0007 and 0011.**

## Data and index

| ADR | Decision | Outcome | Status |
|---|---|---|---|
| [0003](0003-layout-aware-pdf-parsing.md) | Layout-aware PDF parsing with PyMuPDF | No gaps in the numbered paragraphs of either guideline | accepted |
| [0002](0002-structural-chunking.md) | Structural, parent-child chunking | No retrieval gain over fixed-size chunks; kept for the citations | accepted |
| [0004](0004-hybrid-index-bge-m3-qdrant.md) | Hybrid index: bge-m3 in Qdrant | Dense and sparse vectors from one multilingual model | accepted |
| [0022](0022-consolidated-texts.md) | Consolidated texts at a fixed date | The law in force, with no significant change in retrieval | accepted |

## Retrieval

| ADR | Decision | Outcome | Status |
|---|---|---|---|
| [0007](0007-layered-retrieval.md) | Layered retrieval | Largest gain: MRR 0.204 to 0.452 on dev (p 0.001) | accepted |
| [0008](0008-cross-encoder-reranking.md) | Cross-encoder reranking | Off: no significant gain, 23.6 s per query on CPU | accepted |
| [0009](0009-reference-graph-expansion.md) | Reference graph expansion | Recall@10 0.420 to 0.515 on dev (p 0.002); not confirmed on test | accepted |

## Generation

| ADR | Decision | Outcome | Status |
|---|---|---|---|
| [0010](0010-cited-answer-generation.md) | Cited answers with source ids | The model cannot invent a reference; no valid citation, no answer | accepted |
| [0014](0014-scope-filter.md) | Scope filter | Declines 8 of 8 new out-of-scope questions on dev (0 of 8 without it) and 8 of 8 on test | accepted |
| [0016](0016-claude-api-provider.md) | Claude API provider | Optional and paid; tested only against a simulated API | accepted |
| [0018](0018-open-model-for-the-demo.md) | Open model for the live demo | Gemma 4 12B: no significant loss against Gemini on dev | accepted |
| [0021](0021-paragraph-completion.md) | Complete the paragraphs cut by the chunking | Off: half the cut paragraphs, but three more false abstentions on dev | accepted |

## Evaluation

| ADR | Decision | Outcome | Status |
|---|---|---|---|
| [0005](0005-golden-set-holdout.md) | Golden set from held-out supervisory Q&As | 69 questions; the build excludes them and the evaluation checks it | accepted |
| [0006](0006-dev-test-split-and-statistical-acceptance.md) | Dev/test split and statistical acceptance | A change needs a significant gain and no significant loss | accepted |
| [0011](0011-generation-evaluation.md) | Evaluation of the answers | Own metrics with RAGAS definitions, and a judge from another provider | accepted |
| [0015](0015-ci-quick-evaluation.md) | Quick evaluation in CI | Integration tests on every PR; retrieval floors when it changes | accepted |

## Serving and demo

| ADR | Decision | Outcome | Status |
|---|---|---|---|
| [0012](0012-api-and-ui-serving.md) | API and UI | One shared pipeline, one request at a time | accepted |
| [0013](0013-observability-tracing.md) | Observability | Own tracer; Langfuse is optional | accepted |
| [0017](0017-static-demo.md) | Static public demo | Real answers, generated once, failures included | accepted |
| [0019](0019-live-demo-zerogpu.md) | Live demo on ZeroGPU | Prepared, not deployed; speed not measured | proposed |
| [0020](0020-public-copy-without-cnmv-text.md) | Public copy without CNMV text | Prepared and checked, not published | proposed |

## Project

| ADR | Decision | Outcome | Status |
|---|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions | Records are extended with dated sections, not rewritten | accepted |
| [0023](0023-plain-python-no-framework.md) | Plain Python, no framework | Four base dependencies; frameworks need an ADR | accepted |
