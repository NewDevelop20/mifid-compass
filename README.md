# MiFID Compass 🧭

**A RAG assistant for EU investor-protection rules (MiFID II). It answers in Spanish or English, cites the article behind every statement, and declines when the question is out of scope.**

[**Try the demo**](https://huggingface.co/spaces/NewDevelop20/mifid-compass) · [Results](#results) · [Architecture](#architecture) · [Design decisions](docs/adr/README.md) · [Quickstart](#quickstart)

![A question about a 10 % loss is answered in Spanish; clicking its citation highlights the words of the English regulation it rests on. A question about trading venues is declined as out of scope.](docs/assets/demo.gif)

The demo shows real answers generated once, including the ones that went wrong, with a note on what failed. It does not take new questions yet.

> ⚠️ Portfolio project. Answers are informational and are not legal advice.

## In short

- **Finds the right rule first.** On 23 questions kept apart from development, the mean reciprocal rank of the first relevant provision doubled, from 0.257 to 0.523 (p = 0.003).
- **Answers more, and better.** On the same questions, undue refusals fell from 48 % to 17 % (p = 0.01) and answer correctness rose from 0.207 to 0.285 (p = 0.04).
- **Cites what it says.** A second model, used as judge, found that 98.7 % of the citations support their statement.
- **Costs nothing to run.** Open-source components and free API tiers. The LLM is changed in the configuration: Ollama, any OpenAI-compatible API, or Claude (optional, paid).

Correctness is still low in absolute terms. [How to read the results](#how-to-read-them) explains why, and what these numbers do not prove.

## The problem

Compliance, product and sales teams at banks, brokers and fintechs ask questions such as:

- *What must a firm assess before recommending a product to a retail client?*
- *Can an independent adviser receive inducements?*
- *What cost information must be disclosed before the service is provided?*

The answer is rarely in one place. It is spread over four regulatory layers:

| Layer | Sources | Format | Language |
|---|---|---|---|
| Level 1: law | MiFID II, MiFIR | EUR-Lex text | EN, ES (MiFID II) |
| Level 2: delegated acts | Delegated Regulation 2017/565, Delegated Directive 2017/593 | EUR-Lex text | EN |
| Level 3: supervisors | ESMA guidelines, ESMA and CNMV Q&As | PDF, Markdown | EN, ES (CNMV) |
| National law | Ley 6/2023 (Spain) | BOE HTML | ES |

A generic "chat with your PDF" pipeline struggles here. Articles refer to each other, Q&As interpret the law without being the law, and people ask in Spanish about documents in English.

**Scope of v1:** suitability and appropriateness, product governance, inducements, costs and charges, client information and reporting, best execution, client assets, and conflicts of interest.

## Architecture

```mermaid
flowchart TB
    subgraph Build["Build the index"]
        direction LR
        SRC["EUR-Lex · BOE · ESMA · CNMV"] --> PARSE["One parser per format"]
        PARSE --> CHUNK["Chunks that follow<br/>articles and paragraphs"]
        CHUNK --> VDB[("Qdrant<br/>dense + sparse, bge-m3")]
        PARSE --> GRAPH[("Graph of<br/>cross-references")]
    end

    subgraph Ask["Answer a question"]
        direction LR
        SEARCH["Search the law and<br/>the supervisors'<br/>texts separately"] --> EXPAND["Add articles named<br/>in the question or<br/>cited by top results"]
        EXPAND --> LLM["LLM answers<br/>from at most<br/>10 sources"]
        LLM --> CHECK{"Citations<br/>valid and<br/>in scope?"}
        CHECK -->|yes| ANSWER["Cited answer"]
        CHECK -->|no| ABSTAIN["Refusal"]
    end

    subgraph Measure["Measure every change"]
        direction LR
        GOLD["Official Q&As<br/>kept out of the index"] --> EVAL["Paired tests on dev,<br/>one confirmation on test"]
    end

    Build --> Ask --> Measure
```

What makes it different from a basic RAG:

- **Two searches instead of one.** Q&As are written like questions, so they push the law out of a single ranking. Searching the law and the supervisors' texts separately, then merging, gave the largest gain ([ADR 0007](docs/adr/0007-layered-retrieval.md)).
- **Cross-references are data.** 2,764 references such as "Article 25(2)" form a graph, used to bring in the articles that the best results cite ([ADR 0009](docs/adr/0009-reference-graph-expansion.md)).
- **The model cannot invent a citation.** It cites numbered sources, and the code turns the numbers into legal references. An answer without a valid citation is replaced by a refusal ([ADR 0010](docs/adr/0010-cited-answer-generation.md)).
- **Scope is a rule, not a prompt.** Asking the model to stay in scope did not work. A check on the provisions it cites did ([ADR 0014](docs/adr/0014-scope-filter.md)).

| Component | Choice |
|---|---|
| Language and tooling | Python 3.12, `uv`, `ruff`, `mypy` (strict), `pytest`, Pydantic |
| Parsing | `beautifulsoup4` + `lxml` (HTML), `pymupdf` (PDF), own Markdown parsers |
| Embeddings and search | `BAAI/bge-m3`, Qdrant, SQLite for the full articles |
| LLM | Gemini free tier, Ollama, or Claude; Gemma 4 12B measured as the open model |
| Evaluation | Own metrics with the RAGAS definitions, judge from another provider |
| Serving | FastAPI, Streamlit, Docker Compose |
| Observability | Own tracer (local JSONL), optional export to Langfuse |

There is no orchestration framework, on purpose ([ADR 0023](docs/adr/0023-plain-python-no-framework.md)).

## Results

The questions are 69 official ESMA and CNMV Q&As whose text is **kept out of the index**, split into dev (to decide) and test (run once per phase, to confirm); 66 of them have provisions to look for. A change is adopted when a paired test shows a significant gain and no significant loss ([ADR 0006](docs/adr/0006-dev-test-split-and-statistical-acceptance.md)).

### Test: 23 questions, not used to decide anything

| Metric | Before | After | p |
|---|---|---|---|
| MRR (rank of the first relevant provision) | 0.257 | **0.523** | 0.003 |
| Recall@10 | 0.428 | 0.449 | 0.87 |
| Answer correctness | 0.207 | **0.285** | 0.04 |
| Undue refusals (lower is better) | 0.478 | **0.174** | 0.01 |
| Faithfulness | 0.931 | 1.000 | 0.50 |
| Citation precision | 0.931 | 0.987 | n.s. |

"Before" is plain hybrid search for the two search metrics, and the first prompt (`answer-v1`) for the answers. "After" is the default configuration. Faithfulness and citation precision only cover the questions that were answered.

### Dev: what each retrieval step adds (43 questions, laptop CPU)

| Configuration | Recall@5 | Recall@10 | MRR | p50 latency |
|---|---|---|---|---|
| Fixed-size chunks, hybrid | 0.186 | 0.271 | 0.212 | 0.5 s |
| Structural chunks, dense | 0.221 | 0.359 | 0.246 | 0.6 s |
| Structural chunks, hybrid (baseline) | 0.215 | 0.289 | 0.215 | 0.7 s |
| + separate search for law and supervisors | 0.343 | 0.424 | 0.470 | 1.5 s |
| + provisions cited in the question | 0.393 | 0.444 | 0.570 | 1.5 s |
| **+ cross-reference graph (default)** | **0.393** | **0.512** | **0.570** | **2.3 s** |

### What did not work

- **Structural chunking does not improve retrieval** over fixed-size windows (MRR 0.215 against 0.212, p = 0.94). It stays because each chunk maps to a legal unit that can be cited ([ADR 0002](docs/adr/0002-structural-chunking.md)).
- **The cross-encoder reranker is off.** It gave no significant gain at 23.6 s per query on CPU ([ADR 0008](docs/adr/0008-cross-encoder-reranking.md)).
- **Translating the question is off.** No significant gain, and about 10 s more per query ([details](docs/eval/bilingual-query.md)).
- **Completing the paragraphs that chunking cuts is off.** It halves the cut paragraphs (1.95 to 0.98 per question) and fixes the example that motivated it. But over two runs on dev it added three undue refusals out of 43 on average, and correctness did not improve (0.309 without it, 0.289 with it, p = 0.22) ([ADR 0021](docs/adr/0021-paragraph-completion.md)).
- **The Recall@10 gain seen on dev was not confirmed on test.**

### Scope filter

On new questions, half about other MiFID II topics and half valid, it was measured on dev and then once on test:

| | Dev (16 questions) | Test (16 questions) |
|---|---|---|
| Out-of-scope questions declined | 8 of 8 (0 of 8 without the filter) | 8 of 8 |
| Valid questions declined | 1 of 8, by the model and not by the filter | 0 of 8 |

### Open model, for the live demo

The live demo is not deployed yet. It will use **Gemma 4 12B**, an open model, and an index without the CNMV texts, which have no reuse licence. This is that configuration, not the default one of the tables above:

| Metric | Dev (43 questions) | Test (23 questions) |
|---|---|---|
| Answer correctness | 0.320 | 0.350 |
| Undue refusals | 5 of 43 | 0 of 23 |
| Faithfulness | 0.974 | 1.000 |
| Citation precision | 0.960 | 1.000 |

- **Read both columns together.** Test came out better, but on few questions, and dev did show an unsupported claim ([plan and result](docs/eval/phase8-test-run.md)).
- **It is not shown to be better than Gemini.** With the same index, dev shows no significant loss: faithfulness 0.992 against 1.000, and citation recall 0.981 against 1.000 ([ADR 0018](docs/adr/0018-open-model-for-the-demo.md)). On test, no difference with the default pipeline is significant.
- **Leaving out the CNMV texts has a cost.** On the same dev questions, correctness goes from 0.354 to 0.313, and undue refusals from 2 to 5 of 42, with the three new ones on CNMV questions. No difference is significant, but the direction is negative ([ADR 0019](docs/adr/0019-live-demo-zerogpu.md)).

### How to read them

- **Correctness is a lower bound.** The official answer is not in the index on purpose, so the system can only answer from the law and other guidance. A right but shorter answer also loses points.
- **The samples are small.** With 23 and 43 questions, only large effects can be detected, and "no significant difference" does not mean "equal".
- **Repeating a run changes the scores**, even at temperature 0: the correctness of one question moves by 0.11 to 0.13 on average between two identical runs. The other comparisons on this page come from a single run of each variant.
- **The judge is an LLM** (`gpt-oss-120b`). The author checked 20 of its verdicts by hand and agreed with all of them, but none was an unsupported claim, so this does not show that the judge would catch one.
- **The generator was requested as `gemini-2.5-flash`.** Google [routes that name to `gemini-3.5-flash-lite` since 2026-12-01](https://aistudio.google.com/docs/deprecations?hl=en), before these runs, so that model most likely wrote the answers. Both prompts ran under the same name, so the comparison between them stands.
- **The golden set was revised on 2026-12-22.** Dev was measured again. The first test table is from before, because test runs once per phase ([details](docs/eval/golden-set-revision.md)).

Every run, with 95 % intervals, is in [`eval/reports/`](eval/reports/).

## Quickstart

```bash
git clone https://github.com/NewDevelop20/mifid-compass.git
cd mifid-compass
cp .env.example .env            # choose LLM provider and models
uv sync --extra parsing --extra index   # install dependencies

uv run python -m mifid_compass.ingest.download   # fetch the sources with a URL in data/manifest.yaml
uv run python -m mifid_compass.ingest.parse      # parse into data/processed/
uv run python -m mifid_compass.index.build       # chunk, embed (bge-m3) and index
uv run python -m mifid_compass.retrieval.graph   # cross-reference graph
```

Serve it (API on :8000, UI on :8501), either with Docker Compose:

```bash
docker compose up -d --build api ui
```

or directly:

```bash
uv sync --extra api --extra index --extra ui
uv run uvicorn mifid_compass.api.main:app --port 8000
uv run streamlit run app/ui.py
curl -s localhost:8000/ask -H 'content-type: application/json' \
  -d '{"question": "¿Puede un asesor independiente recibir incentivos?"}'
uv run python -m mifid_compass.observability.report   # p50/p95 latency, tokens, cost per query
```

Traces go to `data/traces/traces.jsonl` and, with `MIFID_LANGFUSE_*` set, to Langfuse
(ADR 0013).

Run the evaluation:

```bash
uv run python -m mifid_compass.eval.retrieval --mode hybrid --label my-run   # retrieval, dev split
uv run python -m mifid_compass.eval.generation --label my-gen-run            # generation, needs a judge (MIFID_JUDGE_*)
```

Rebuild the static demo (`demo/site`, ADR 0017):

```bash
uv run python -m mifid_compass.demo.run       # ask the questions of configs/demo.yaml (LLM + index)
uv run python -m mifid_compass.demo.publish   # write the data of the page (no LLM)
python -m http.server --directory demo/site   # preview on :8000
hf upload NewDevelop20/mifid-compass demo/site . --repo-type space   # publish (needs `hf auth login`)
```

Prepare the live demo (`demo/live`, ADR 0019; not deployed yet). It needs the index and uploads nothing:

```bash
uv run python -m mifid_compass.demo.bundle    # the Space's folder, in data/demo/space
```

Work on it:

```bash
uv sync --extra parsing --extra index --extra api   # the dev tools are installed by default
uv run pre-commit install                           # ruff, mypy and commit-message checks
uv run pytest
```

## Repository structure

```
mifid-compass/
├── src/mifid_compass/
│   ├── ingest/        # downloaders + parsers (html_legal, pdf_guidelines, qa)
│   ├── chunking/      # structural chunking, cross-reference extraction
│   ├── index/         # embeddings, Qdrant collections
│   ├── retrieval/     # hybrid search, reranking, query rewriting, expansion
│   ├── generation/    # prompts, LLM providers, citation formatting
│   ├── eval/          # golden set, metrics, reports
│   ├── demo/          # answers and data of the static demo
│   └── api/           # FastAPI app
├── app/               # Streamlit UI
├── demo/site/         # static demo page
├── demo/live/         # live demo (Gradio on ZeroGPU)
├── configs/           # experiment configurations (YAML)
├── data/manifest.yaml # source URLs, versions and local paths
├── sources/           # EUR-Lex texts and ESMA/CESR Q&As exported to Markdown
├── docs/adr/          # architecture decision records
├── tests/
├── docker-compose.yml
└── .github/workflows/ # lint, tests, evaluation smoke test
```

## Design decisions

Each relevant decision has a short record with its context, the alternatives and what was measured. Start with the [index](docs/adr/README.md), or with these four:

- [0005: a golden set from held-out official Q&As](docs/adr/0005-golden-set-holdout.md), and how leakage is prevented
- [0006: dev/test split and statistical acceptance](docs/adr/0006-dev-test-split-and-statistical-acceptance.md)
- [0007: layered retrieval](docs/adr/0007-layered-retrieval.md), the change with the largest effect
- [0011: evaluating the answers](docs/adr/0011-generation-evaluation.md) with a second model as judge

## Limitations

- **Confidence can be high in an incomplete answer.** A long paragraph can be split between chunks, and the model does not notice the missing part. The "Conveniencia" example of the demo shows it, and the fix that was tried costs more than it gives ([ADR 0021](docs/adr/0021-paragraph-completion.md)).
- **Level 2 is under-represented for questions in Spanish**, because the delegated acts are indexed only in English.
- **The texts are a snapshot.** Consolidated versions are indexed at a fixed date ([ADR 0022](docs/adr/0022-consolidated-texts.md)), and ESMA's Q&As stop at the end of 2023.
- **One request at a time.** The service is built for a laptop, not for concurrent users ([ADR 0012](docs/adr/0012-api-and-ui-serving.md)).

**Next:** a live demo with an open model, detection of new versions of the sources, and a larger golden set.

## Data sources & licensing

The code and documentation are under the [MIT License](LICENSE). **It does not cover third-party texts**: the official documents in `sources/`, and the questions, answers and excerpts taken from them in `eval/`, `data/cache/`, `demo/` and `tests/`. Those keep the terms of their publishers (EU, ESMA, BOE).

All sources are public and listed in `data/manifest.yaml`. The EUR-Lex texts (which block automated downloads) and part of the ESMA/CESR Q&As are stored in `sources/` as Markdown exports. The other documents (Ley 6/2023 from the BOE, the ESMA guidelines, the ESMA investor-protection Q&As and the CNMV Q&As) are fetched by the download script and are not committed. EU legal texts are reused under the EUR-Lex reuse policy, and ESMA content with acknowledgement of the source. The CNMV grants no reuse licence, so the public repository does not reproduce its Q&As: those golden items keep their labels, and the evaluation reads the text from the CNMV document after `ingest.download` and `ingest.parse` ([ADR 0020](docs/adr/0020-public-copy-without-cnmv-text.md)).

## Author

**Vicente Navas Moya** — AI Engineer · LLMs & AI agents · Fintech
[LinkedIn](https://www.linkedin.com/in/vicente-navas-moya-07aa14203/)
