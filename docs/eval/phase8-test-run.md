# Test run of Phase 8

## Plan

Written on 2026-12-30 and committed (`99429d2`) before any answer or metric of this run existed. ADR 0006 allows one run on
the test split per phase, on the configuration chosen on dev. Nothing is tuned on the result.

### What runs

1. **The live demo, as it will be deployed** (label `p8-gemma-public-test`): Gemma 4 12B, prompt
   `answer-v2`, scope filter, and the public index without CNMV texts. It answers the 23 test
   questions of the golden set and the 12 out-of-scope questions, with the same judge as on dev.
   The 12 out-of-scope questions are not split, so they were already seen on dev.
2. **The scope filter** on the 16 test questions of `eval/golden/scope.yaml`, with Gemma and the
   public index (`p8-gemma-public-scope-test`) and with the default pipeline
   (`p8-scope-test`, Gemini and the full index).

The default pipeline is not judged again. Its test result from Phase 6 (`p6-gen-v2-test`) stays:
this phase did not change its prompt or its retrieval configuration.

### What is reported

- The means with their intervals, and the errors and loops. A loop counts as an error and is named.
- The paired comparison with `p6-gen-v2-test`, as a reference only. Three things differ at once
  (model, index without CNMV texts, scope filter), and the full index changed slightly after Phase 6
  (six CNMV Q&As were excluded). It cannot say which one causes a difference.
- What we expect from dev: correctness about 0.32, faithfulness about 0.97 and false abstention about
  0.12. With 23 questions, each one moves false abstention by 4 points.

The live demo is held back only if the run shows a failure that dev did not: a scope question that
is wrongly answered or rejected more than once, invalid citations, or errors in more than 2 of the
23 questions. Otherwise the numbers are published as they are.

## Result (30 and 31 December 2026)

**Live demo, 23 golden questions and 12 out-of-scope questions** (`p8-gemma-public-test`), with the dev
result of the same configuration (`p8-gemma-public-dev`, 43 questions):

| Metric | Test, mean [95% CI] | Dev, mean |
|---|---|---|
| Answer correctness | 0.350 [0.293, 0.412] | 0.320 |
| Faithfulness | 1.000 (n = 23) | 0.974 (n = 38) |
| Citation precision | 1.000 (n = 23) | 0.960 (n = 37) |
| Citation recall | 1.000 (n = 23) | 0.936 (n = 38) |
| False abstention | 0 of 23 | 5 of 43 |
| Out-of-scope abstention | 11 of 12 | 11 of 12 |

There were no errors, loops or invalid citations. The out-of-scope question that it answers is the one
about DORA, as on dev. A mean of 1.000 on 23 questions does not mean that the model never fails: dev
found an unsupported claim and five false abstentions. Read both columns together.

**Scope filter, 16 new questions:** 8 of 8 out-of-scope questions rejected and 0 of 8 valid ones, with
Gemma and with the default pipeline. One Gemini call failed with a server error (503) and the command
was repeated for that question only.

**Against Phase 6** (`p6-gen-v2-test`, paired, reference only): correctness from 0.285 to 0.350 (95% CI of
the difference -0.019 to +0.145, p 0.16) and false abstention from 0.174 to 0.000 (p 0.13). No
difference is significant.

None of the conditions to hold back the demo is met. Nothing was changed because of this run.
