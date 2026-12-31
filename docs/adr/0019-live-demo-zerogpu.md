# ADR 0019 — Live demo: Gradio on ZeroGPU, with a public copy of the index

- **Status:** proposed; prepared but not deployed, and its speed is not measured
- **Date:** 2026-12-28

## Context

The live demo runs Gemma 4 12B (ADR 0018) with no budget. A free Hugging Face account older than
30 days can host ZeroGPU Spaces. They have three limits that shape the design
([documentation](https://huggingface.co/docs/hub/spaces-zerogpu), copy of 2026-12-27):

- only the Gradio SDK works;
- the GPU (48 GB) is attached only while a decorated function runs, 60 seconds by default;
- visitors have a daily GPU quota: 2 minutes without an account and 5 with a free one.

All the files of a public Space can be downloaded, and CNMV publishes no reuse licence.

## Decision

- **The same pipeline.** The page calls the service of the API with a new provider, `LocalLLM`. The
  retrieval, the prompt, the citation checks and the scope filter do not change.
- **Only the model uses the GPU.** Retrieval runs on the CPU, so it spends no quota.
- **A public copy of the index** (`demo.bundle`). It holds the documents of the publishers that
  allow reuse, the same allow-list as the static demo (ADR 0017). Vectors are copied, not computed again.
- **A lower limit of new tokens** (1,536) than in the benchmark. An answer that loops is cut,
  and the visitor sees a message instead of a partial answer.
- **Nothing is stored.** The service has no trace sink, and failures are logged by type only.
- **The page treats every text as untrusted** and escapes it.
- **The Space is a generated folder.** The command writes it and uploads nothing.

## Alternatives rejected

- **The full index in a private dataset**, read with a token: visitors would not see the files,
  but the answers could still reproduce CNMV texts, and the public repository could not
  rebuild the demo.
- **The Gemini API:** its free tier may not serve users in the EEA.
- **A quantized model on the CPU:** free CPU Spaces with Gradio or Docker need a paid plan, and it
  would be another model to measure.
- **Reusing the page of the static demo:** ZeroGPU only runs Gradio. The rules on what may be shown
  are shared; the page is not.

## Consequences

- **Retrieval without the CNMV document shows no significant loss on dev** (43 questions, 2026-12-28):
  MRR 0.577 to 0.576 (p 0.24) and recall@10 0.469 to 0.471 (p 1.00). No golden label points to the
  CNMV, so these metrics cannot see what its texts add: with the full index, one of them is in
  the first ten results of 41 of the 43 questions.
- **Gemma's answers show no significant loss either, but the direction is negative** (`p8-gemma-dev`
  against `p8-gemma-public-dev`, paired). Correctness goes from 0.354 to 0.313 (n = 41, 95% interval
  of the difference −0.096 to +0.010), faithfulness from 1.000 to 0.972 (n = 36), and false
  abstention from 0.048 to 0.119 (2 to 5 of 42, interval 0.000 to +0.143). The three new abstentions
  are CNMV questions. With 43 questions this does not prove that both are equal. The effect is
  accepted, because the texts cannot be published, and the page tells the visitor.
- `transformers` is newer than in the lock file (5.27.1 against 5.22.1). On the same questions both
  versions return the same first ten results.
- To measure on the first deployment: load time, seconds per answer and quota per question.
  `gpu_seconds` and `max_new_tokens` are starting values.
- A repair turn (invalid JSON) is a second GPU call. On dev, 2 of 71 answers needed it.
- Requests are answered one at a time; the queue holds 20.
