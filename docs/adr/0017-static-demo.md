# ADR 0017 — Static public demo from pre-computed answers

- **Status:** accepted, published on 2026-12-28; the live version is in ADR 0018 and ADR 0019
- **Date:** 2026-12-23

## Context

The project needs something public to show before the live demo is possible. A live demo has
three constraints today: the Gemini free tier may not serve users in the EEA, the speed
of the chosen open model on ZeroGPU is not measured yet (ADR 0018), and free ZeroGPU Spaces need an account older
than 30 days (about 22 January 2027). Static Hugging Face Spaces are free and use no compute.

Not every source can be reproduced. EUR-Lex, BOE and ESMA allow reuse with attribution and
some notices. CNMV publishes no reuse licence.

## Decision

A static page (`demo/site`) shows answers that the real pipeline generated once.

1. `python -m mifid_compass.demo.run` asks the questions of `configs/demo.yaml` through the same
   service as the API and stores the full responses in `data/demo/` (not committed).
2. `python -m mifid_compass.demo.publish` writes `demo/site/data/examples.json`, the only data the
   page reads. It makes no LLM calls, so its rules can be tested:
   - text and quotes are kept only for publishers with a reuse permission (an allow-list); any
     other source becomes a reference with a link to the official document;
   - an answer that copies more than 15 words in a row from a withheld source stops the export;
   - a quote is highlighted only if it is literally in the text the LLM saw (fragment by fragment
     when the LLM shortened it);
   - all answers must come from the same model and prompt.
3. The page is plain HTML, CSS and JavaScript, with no build step and no third-party requests.
   Answers are inserted as text, never as HTML.

**Selection.** The questions were fixed before any answer was seen, and all the answers are
published. They cover each v1 topic plus a borderline case, an out-of-scope question and a
request for personal advice. None comes from a test split. The page shows the held-out metrics,
including the weak one (answer correctness), next to the examples. Answers are never edited; a
flawed one carries the author's note on what is wrong with it (3 of the first 13).

**Gemini terms.** Google claims no ownership of the output and leaves its publication to the
user's judgement. The EEA restriction is about making an application that uses the API available
to users. This page does not call the API, so we read it as not affected. This is our reading,
not legal advice.

## Alternatives considered

- **Streamlit or Gradio Space with stored answers:** needs a paid plan or ZeroGPU to show static
  data.
- **Wait for the live version:** nothing to show for a month, and still a need for examples while
  a ZeroGPU Space wakes up.
- **Reusing the benchmark answers:** they come from the golden set, whose CNMV questions are
  verbatim, and the reports do not store the text of the sources.

## Consequences

- Visitors cannot ask their own questions; the page says so at the top.
- The examples do not change with the system. After a change in retrieval, prompt or model, run
  both commands again.
- The examples keep the shape of the API response, so the live version can reuse the page.
