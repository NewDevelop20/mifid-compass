# Generation benchmark (Phase 6): how to run it

Design and metric definitions: ADR 0011. Results: `eval/reports/generation_benchmark.md`
(one row per run) and `eval/reports/generation/*.json` (per item: answer, citations, judge
verdicts). The real benchmark needs the local index and two API keys, so it runs on the
PC. CI only runs the fakes in `tests/test_eval_generation.py`.

## 1. Keys (`.env`)

The generator is `MIFID_LLM_*`, as for `generation.ask`. The judge is `MIFID_JUDGE_*` and
must use a different provider. A free Groq key comes from https://console.groq.com/keys.

```dotenv
MIFID_LLM_PROVIDER=openai_compatible
MIFID_LLM_MODEL=gemini-3.5-flash-lite
MIFID_LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
MIFID_LLM_API_KEY=...
MIFID_LLM_MAX_TOKENS=4096

MIFID_JUDGE_PROVIDER=openai_compatible
MIFID_JUDGE_BASE_URL=https://api.groq.com/openai/v1
MIFID_JUDGE_MODEL=openai/gpt-oss-120b
MIFID_JUDGE_API_KEY=gsk_...
MIFID_JUDGE_MAX_TOKENS=4096
```

**Runs up to 2026-12-22 used `MIFID_LLM_MODEL=gemini-2.5-flash`.** The LLM cache is keyed by
the requested model name:
- to reproduce those runs from the cache without calls, set the old name;
- with the new name every generator prompt is a new call, and the judge is called again for
  each answer whose text changes. Use new labels, and re-run the reference before comparing.

## 2. Screen the skew levers with retrieval only (no LLM, about 1 minute each)

The commands are for PowerShell, from the root of the repository.

```powershell
$env:HF_HUB_OFFLINE = "1"
uv run python -m mifid_compass.eval.retrieval --questions es --label p6-default-es
uv run python -m mifid_compass.eval.retrieval --questions es --label p6-eu-national-es `
  --retrieval-config configs/experiments/retrieval-eu-national.yaml
uv run python -m mifid_compass.eval.retrieval --questions es --label p6-graph-eu-es `
  --retrieval-config configs/experiments/retrieval-graph-eu.yaml
uv run python -m mifid_compass.eval.retrieval --questions es --label p6-eu-national-graph-eu-es `
  --retrieval-config configs/experiments/retrieval-eu-national-graph-eu.yaml

# paired comparison against the default (ADR 0006 verdict)
$ref = (Get-Item eval/reports/*_p6-default-es.json).FullName
foreach ($c in "p6-eu-national-es", "p6-graph-eu-es", "p6-eu-national-graph-eu-es") {
  uv run python -m mifid_compass.eval.compare $ref (Get-Item "eval/reports/*_$c.json").FullName
}
```

The log line `layer mix@10` now also shows `layer_level_1`, `layer_level_2`,
`layer_national` and `lang_es`, the number of such units among the first 10.

## 3. Generation benchmark on dev

```powershell
# trial on 2 items: checks both keys (report .partial.json, not added to the table)
uv run python -m mifid_compass.eval.generation --label p6-trial --limit 2 --no-oos

# full dev run: 43 golden (45 before the 2026-12-22 revision) + 12 out-of-scope questions
uv run python -m mifid_compass.eval.generation --label p6-gen-default-dev
```

**Exit code 3** means that a daily quota ran out (HTTP 429 after the retries). Every answer
obtained so far is in `data/cache/llm_calls.jsonl`. Run **the same command** again later,
for example the next day, and it resumes without repeating calls. `--no-judge` gives the
deterministic metrics only (abstention, label citation precision, context recall and mix),
using the generator alone.

For a lever accepted in step 2, run the benchmark with its configuration and compare:

```powershell
uv run python -m mifid_compass.eval.generation --label p6-gen-eu-national-dev `
  --retrieval-config configs/experiments/retrieval-eu-national.yaml
uv run python -m mifid_compass.eval.compare `
  (Get-Item eval/reports/generation/*_p6-gen-default-dev.json).FullName `
  (Get-Item eval/reports/generation/*_p6-gen-eu-national-dev.json).FullName `
  --metrics answer_correctness faithfulness citation_precision context_recall
```

## 4. Test, once at the end of the phase

The default prompt is `answer-v2`. `answer-v1` is the Phase 5 reference, compared on the same
items.

```powershell
uv run python -m mifid_compass.eval.generation --split test --label p6-gen-v2-test
uv run python -m mifid_compass.eval.generation --split test --label p6-gen-v1-test `
  --generation-config configs/experiments/generation-prompt-v1.yaml
uv run python -m mifid_compass.eval.compare `
  (Get-Item eval/reports/generation/*_p6-gen-v1-test.json).FullName `
  (Get-Item eval/reports/generation/*_p6-gen-v2-test.json).FullName `
  --metrics answer_correctness false_abstention non_answer faithfulness citation_precision correct_abstention
```

`false_abstention` and `non_answer` are lower-is-better: the verdict and the better/worse
columns take that into account.

**Quotas.** A 429 whose `Retry-After` is longer than 120 s (`MIFID_LLM_MAX_RETRY_AFTER_S`,
`MIFID_JUDGE_MAX_RETRY_AFTER_S`) is a per-day limit. The run stops with exit code 3 instead
of sleeping for hours. The Groq free tier resets about 24 h after the first call of the day.

## 4b. Validate the judge (by hand, no API calls)

```powershell
uv run python -m mifid_compass.eval.judge_agreement export `
  (Get-Item eval/reports/generation/*_p6-gen-v2-dev.json).FullName -n 20
# fill human_supported (yes/no) in eval/reports/judge_sample_p6-gen-v2-dev.csv
uv run python -m mifid_compass.eval.judge_agreement score eval/reports/judge_sample_p6-gen-v2-dev.csv
```

The judge's verdicts are in the sidecar `.judge.json`: do not open it before labelling.
`judge_lenient` (the judge says supported, the human does not) is the error that would
inflate faithfulness.

To label without opening the documents, export the same sample (same seed, same rows)
with the text of the sources the judge was shown; it needs the local index:

```powershell
uv run python -m mifid_compass.eval.judge_agreement export `
  (Get-Item eval/reports/generation/*_p6-gen-v2-dev.json).FullName -n 20 --with-sources
# -> eval/reports/judge_sample_p6-gen-v2-dev_sources.csv (adds cited_sources_text)
```

A text is written only if the rebuilt judge prompt is in `data/cache/llm_calls.jsonl`
(proof that it is what the judge received). If the index changed since the run, the
missing texts are rebuilt from `data/processed` (same cache check); otherwise the cell
says it could not be recovered.

## 5. Commit the results

```powershell
git add eval/reports/generation eval/reports/generation_benchmark.md data/cache/llm_calls.jsonl
git commit -m "docs(eval): phase 6 generation benchmark results"
```

The committed cache makes the numbers reproducible without keys: re-running a command
reads every answer from it.

## 6. Measure an open model on a free GPU

The demo will answer with an open model (ZeroGPU), so it has to be measured first with the
same benchmark. The model runs in a free GPU notebook that needs neither the repository nor
any key: only the prompts go out and only the answers come back, through the LLM cache.

```powershell
uv run python -m mifid_compass.eval.offline export --model Qwen/Qwen3.5-9B
# -> data/offline/requests_qwen-qwen3.5-9b_answer-v2_dev.jsonl (private: it holds CNMV texts)
```

With a Kaggle account (free; the phone must be verified to get GPU and internet) the CLI does
the rest. Dataset and kernel are private:

```powershell
uv tool install kaggle
kaggle auth login                      # opens the browser once
python scripts/kaggle_bundle.py data/offline/requests_qwen-qwen3.5-9b_answer-v2_dev.jsonl `
  --user KAGGLE_USER --model Qwen/Qwen3.5-9B --revision COMMIT --name qwen-v2
kaggle datasets create -p data/offline/kaggle/qwen-v2/dataset
kaggle kernels push -p data/offline/kaggle/qwen-v2/kernel
kaggle kernels status KAGGLE_USER/mifid-run-qwen-v2
kaggle kernels output KAGGLE_USER/mifid-run-qwen-v2 -p data/offline/kaggle/qwen-v2/output
```

A 12B model (Gemma 4 12B) also needs `--prefill-chunk-size 256` in the bundle command: with the
default of 1024 it runs out of GPU memory on the longest prompts. The answers do not depend on it.

Back on the PC:

```powershell
uv run python -m mifid_compass.eval.offline import data/offline/kaggle/qwen-v2/output/responses.jsonl
uv run python -m mifid_compass.eval.offline export --model Qwen/Qwen3.5-9B   # repair turns
```

If it writes prompts, build the bundle again and upload it with `kaggle datasets version -p
data/offline/kaggle/qwen-v2/dataset -m "repair turns"`. Repeat until the export writes 0 prompts. If an answer
is truncated because the model loops, import it with `--keep-truncated`: it counts as an error. Then run the benchmarks with the model name and an
address that does not exist, so that a missing answer fails instead of calling a provider:

```powershell
$env:MIFID_LLM_PROVIDER="openai_compatible"; $env:MIFID_LLM_MODEL="Qwen/Qwen3.5-9B"
$env:MIFID_LLM_BASE_URL="http://localhost:9/v1"; $env:MIFID_LLM_API_KEY="none"
uv run python -m mifid_compass.eval.generation --label p8-qwen-dev   # calls the judge
uv run python -m mifid_compass.eval.scope --label p8-qwen-scope-dev
```
