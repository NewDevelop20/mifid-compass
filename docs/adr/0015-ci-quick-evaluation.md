# ADR 0015 — Integration tests and a quick evaluation in CI

- **Status:** accepted
- **Date:** 2026-12-22

## Context

CI ran lint, types and unit tests, so a change could break the retrieval quality without any
check failing. The full benchmark needs the index, bge-m3 (2.3 GB), an LLM and a judge limited
to about 100 calls a day on the free tier.

## Decision

Three levels, from cheap to expensive:

| Level | When | Needs | Fails when |
|---|---|---|---|
| Integration tests (`tests/integration`) | every PR | nothing | the pipeline breaks |
| Quick retrieval (`eval.quick`) | PRs that touch retrieval, weekly, by hand | bge-m3 | recall@10 or MRR fall below a floor |
| Quick generation (`--generation`) | weekly and by hand, on `main` | LLM keys | an answer is broken |

- **Integration tests** run the production code over three committed EU acts, from the parser
  to the HTTP API. Only the models are fake: a hashing embedder and a scripted LLM.
- **Quick evaluation** uses ten fixed dev questions (`configs/quick_eval.yaml`), never test
  ones. All of them were answered well by the retrieval when they were chosen, so a drop means
  a regression. For the same reason, the numbers are not a benchmark.
- **Generation does not gate on means:** with ten items they are too noisy. It costs at most
  10 generator calls and 20 judge calls. It stays off until the repository variable
  `QUICK_EVAL_GENERATION` is `true` and the two keys are stored as secrets.
- **The index is built in CI** from the sources and kept in the Actions cache.

## Alternatives considered

- **Committing the index or hosting it in a private dataset:** another artefact to keep in
  sync and, for the dataset, a token that pull requests from forks do not get.
- **Replaying the committed LLM cache:** the cache key includes the retrieved context, so any
  retrieval change is a cache miss, which is exactly the case to test.
- **The full dev set on every PR:** more than half of the judge's daily quota per run.

## Consequences

- The first run embeds the corpus on CPU and took two hours; later runs only embed what
  changed. It gave the same metrics as the author's PC (recall@10 0.717, MRR 0.867).
- A cache saved by a pull request is not visible from `main`, so the first run on `main`
  builds the index once more. Pull requests can then start from that one.
- CI depends on ESMA, BOE and CNMV being reachable when the cache is empty.
- In a private repository these minutes count against the free allowance of GitHub Actions.
