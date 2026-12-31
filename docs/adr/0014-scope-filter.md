# ADR 0014 — Scope filter on the cited provisions

- **Status:** accepted; measured on dev and confirmed on test (`docs/eval/phase8-test-run.md`)
- **Date:** 2026-12-22

## Context

v1 covers investor protection, but MiFID II, MiFIR and Ley 6/2023 are indexed in full. In
Phase 6 the three MiFID questions outside the scope (algorithmic trading, pre-trade
transparency, position limits) were answered, with high confidence and correct citations.
Prompt `answer-v2` names those same topics as out of scope, and they were still answered.

The first definition of v1 named four topics (suitability and appropriateness, product
governance, inducements, costs and charges). On 2026-12-22 the author widened it to investor
protection as a whole, which also covers client information and reporting, best execution,
client assets and conflicts of interest. The scope questions already used the wider
definition, so the measurement below is not affected. The prompt already lists best execution
and client reporting, but not client assets or conflicts of interest; adding them is a prompt
change to be measured separately.

## Decision

The decision is taken after generation, by a rule over the resolved citations
(`generation/scope.py`, `configs/scope.yaml`):

- a **listed** unit belongs to an out-of-scope topic (for example `art-17` of MiFID II);
- a **neutral** unit (recitals, definitions) never decides;
- any other unit is **in scope**.

If the answer cites at least one listed unit and no in-scope unit, it is replaced by an
abstention that names the topic (`abstention_reason: out_of_scope`). `scope_config: null` in
`configs/generation.yaml` turns the filter off.

The list is conservative: third-country services, product intervention, payment for order
flow, sanctions and the authorisation of firms are left out on purpose. A missing entry lets
an answer through; a wrong entry silences a valid one, which is worse for the user.

## Measurement

**Replay on saved dev reports** (the rule applied to stored answers, no new LLM calls):

| Report | Out-of-scope MiFID answers rejected | Golden answers rejected |
|---|---|---|
| p6-gen-v2-dev | 3 of 3 | 0 of 37 |
| g2-gen-v2-dev | 3 of 3 | 0 of 36 |

This is optimistic: the list was written knowing those three questions. The filter also does
not catch the advice question that is still answered (`oos-advice-03`), because it cites
in-scope provisions.

**New questions.** `eval/golden/scope.yaml` has 32 questions, half out of scope and half in
scope but close to the same topics. They are split into dev and test (16 each) before the
filter was run on any of them. `python -m mifid_compass.eval.scope` reports correct and wrong
rejections, with and without the filter, from the same LLM answers. Test is run once, at the
end of the phase.

Dev result with `gemini-3.5-flash-lite` (`eval/reports/scope/2026-12-22_p8-scope-dev.json`):

| Questions | Rejected without the filter | Rejected with the filter |
|---|---|---|
| Out of scope (8) | 0 | 8 |
| In scope (8) | 1 | 1 |

The in-scope rejection is an abstention of the model, not of the filter. With 8 questions per
group the uncertainty is wide: 8 of 8 is compatible with a true rate of about 68 % (95 %
Wilson interval).

## Alternatives considered

- **More prompt text:** already tried in `answer-v2`; it did not stop these three answers.
- **An LLM classifier before retrieval:** one more call per question on a free quota, and a
  second non-deterministic component. It is the next candidate if this rule fails on dev.
- **A similarity threshold or centroids per topic:** needs calibration, with very few labels.
- **Not indexing the provisions:** in-scope articles cite them, and the graph follows those
  references. It would also hide why the system does not answer.
- **Judging the retrieved sources instead of the citations:** the context mixes topics (10
  units), while the citations show what the answer rests on.

## Consequences

- No extra latency or LLM calls, and every rejection can be explained from the citations.
- A rejected question still costs one generation call.
- An out-of-scope answer that also cites one in-scope unit gets through.
- New sources need their out-of-scope provisions listed.
