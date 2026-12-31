# ADR 0006 — Dev/test split of the golden set and statistical acceptance of improvements

- **Status:** accepted
- **Date:** 2026-11-05

## Context

Phase 4 compares many retrieval configurations: consolidated texts, reranking, query
rewriting, chunk sizes. The golden set (ADR 0005) is small, 68 evaluable items, so two
problems arise:

- **Noise.** With 68 items, one question that moves from rank 2 to rank 1 changes MRR by
  0.007. The 95% interval of the Phase 3 baseline MRR is about ±0.06 (`0,238 [0,18-0,30]`).
  Most of the
  differences between the Phase 3 rows (0.18–0.24) are inside each other's intervals, so
  reading the table as a ranking is not reliable.
- **Overfitting to the exam.** If every change is kept or dropped by looking at the same
  68 questions, the final configuration is tuned to them. The reported number then
  overstates how the system does on unseen questions.

## Decision

**Dev/test split, frozen.** The golden items are split two thirds dev and one third test
(`test_fraction` in `configs/eval.yaml`). The method is the same deterministic, per-item
hash as the holdout: `sha256(f"{seed}:dev-test:{item_id}")`, so there is no random
generator and the split is reproducible from the seed.

- **Stratification.** By source (ESMA, CNMV) and section. Each source sends exactly
  `floor(N/3 + 0.5)` items to test. The items are spread over its sections by largest
  remainder (ties broken by hash). Most sections hold one or two items, so rounding each
  section on its own would have left test at 28 % instead of a third.
- **Result.** 46 dev / 23 test: ESMA 27 / 13, CNMV 19 / 10. It is frozen in
  `eval/golden/golden_split.yaml` (`python -m mifid_compass.eval.golden_split`, which
  never overwrites without `--force`). Golden items added later are reported as
  unassigned until the split is regenerated on purpose.

**Dev by default, test once.** `eval.retrieval` evaluates on dev by default.

- **Test runs:** `--split test` logs a visible warning. It is run once per phase, at the
  end, on the configuration chosen on dev. Its result is reported, and nothing is tuned on
  it afterwards.
- **Phase 3 runs:** `--split all` reproduces them.
- **Reports:** every report records its split, and the ablation table has a `split`
  column.

**Confidence intervals.** Every metric of a report carries a 95 % percentile-bootstrap
interval: 1,000 resamples of the evaluated items with replacement. The seed is in
`configs/eval.yaml`, so the same report always gives the same interval. Intervals are also
computed per question language and per source. The ablation table shows
`mean [lower-upper]`, for example `0,238 [0,17-0,31]`.

**Paired comparison.** `python -m mifid_compass.eval.compare A.json B.json` compares two
reports on the same items, with A as the reference and B as the candidate. For MRR and R@10
it computes the per-item differences d = B − A and reports:

- the paired-bootstrap 95 % interval of the mean of d;
- the two-sided p-value of a paired permutation test (random sign flips of d, 1,000
  resamples);
- in how many items B improves, worsens or ties.

Pairing removes the variance between questions, which dominates the unpaired intervals.
Two configurations can therefore have overlapping intervals and still differ
significantly. A difference is significant when the interval excludes 0 **and**
p < 0.05. Requiring both keeps the rule conservative when the two methods disagree near
the threshold.

**Acceptance rule.** A change is accepted when, on dev:

1. MRR or R@10 improves significantly, and
2. neither of the two worsens significantly.

A change with no significant difference is not adopted for its point estimate. It can be
kept only for another reason (cost, latency, simplicity), and that reason is stated in the
decision. `eval.compare` prints the verdict (ACCEPT / REJECT / NO DIFFERENCE) under this
rule.

## Consequences

- With 45 evaluable dev items, only large effects can be detected: gains of several
  hundredths of MRR, and how many depends on how many items change. Small real gains will often come out as "no
  difference". This is the honest reading of a small golden set; growing it is the only
  way to see smaller effects.
- Several comparisons on the same dev split multiply the chances of a false positive. No
  correction (such as Bonferroni) is applied, because each decision compares one candidate
  with the current reference. The test split is the safeguard: the phase's final
  configuration is confirmed there once.
- The reference row of Phase 4 is the consolidated baseline evaluated on dev. Phase 3 rows
  (`split = all`) stay in the table for history. They are not comparable with dev rows,
  because they cover a different set of items and were run on the original texts.
- If the golden labels or the holdout change, for example the label decisions after the
  consolidation or `excluded_only` from ADR 0005, the reference row must be run again
  before any comparison. `eval.compare` refuses nothing by itself, but it reports items
  present in only one report, and `--strict` turns that into an error.
