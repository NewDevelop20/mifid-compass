"""Answer the prompts of `mifid_compass.eval.offline export` with an open model on a GPU.

Self-contained: it runs in a free GPU notebook (Kaggle, two T4) with no access to the
repository and no keys. It needs a recent `transformers` and `accelerate`:

    pip install -U transformers accelerate
    python generate_offline.py requests.jsonl responses.jsonl --model Qwen/Qwen3.5-9B

Greedy decoding and no reasoning, one prompt at a time: the same way the demo will answer, so
the time per answer is also a measurement. Each answer is flushed at once: after an
interruption, the same command continues where it stopped.

The prompt is read in chunks (`--prefill-chunk-size`). On a T4, PyTorch has no memory-efficient
attention for bfloat16, and one full attention matrix of a 10,000-token prompt takes 3.3 GiB.
Chunks give the same result with a fraction of the memory: a 12B model needs 256 on two T4.
"""

import argparse
import json
import statistics
import time
from pathlib import Path
from typing import Any


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def pending(
    requests: list[dict[str, Any]], done: list[dict[str, Any]], model: str
) -> list[dict[str, Any]]:
    """Requests without an answer yet. The export must be for `model` (it is in the keys)."""
    expected = f"openai_compatible:{model}"
    others = {r["model"] for r in requests} - {expected}
    if others:
        raise SystemExit(f"these prompts were exported for {sorted(others)}, not for {expected}")
    answered = {r["key"] for r in done}
    return [r for r in requests if r["key"] not in answered]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("requests", type=Path)
    parser.add_argument("responses", type=Path)
    parser.add_argument("--model", required=True)
    parser.add_argument("--revision", default=None, help="commit of the model repository")
    parser.add_argument("--dtype", default="auto")
    parser.add_argument("--max-new-tokens", type=int, default=4096)
    parser.add_argument("--prefill-chunk-size", type=int, default=1024)
    args = parser.parse_args()

    todo = pending(read_jsonl(args.requests), read_jsonl(args.responses), args.model)
    print(f"{len(todo)} prompts to answer")
    if not todo:
        return

    import torch
    import transformers

    processor = transformers.AutoProcessor.from_pretrained(args.model, revision=args.revision)
    model = transformers.AutoModelForMultimodalLM.from_pretrained(
        args.model, revision=args.revision, dtype=args.dtype, device_map="auto"
    ).eval()
    print(f"transformers {transformers.__version__}, torch {torch.__version__}, "
          f"revision {args.revision or 'main (not pinned)'}, "
          f"prefill chunks of {args.prefill_chunk_size}")  # fmt: skip
    for gpu in range(torch.cuda.device_count()):
        print(f"GPU {gpu}: {torch.cuda.memory_allocated(gpu) / 2**30:.1f} GiB of weights")
    offloaded = {"cpu", "disk"} & {str(d) for d in getattr(model, "hf_device_map", {}).values()}
    if torch.cuda.is_available() and offloaded:
        raise SystemExit(f"the model does not fit on the GPUs: layers on {sorted(offloaded)}")
    eos = model.generation_config.eos_token_id
    stops = set(eos if isinstance(eos, list) else [eos])

    seconds: list[float] = []
    with args.responses.open("a", encoding="utf-8") as out:
        for n, request in enumerate(todo, 1):
            messages = [
                {"role": "system", "content": [{"type": "text", "text": request["system"]}]},
                {"role": "user", "content": [{"type": "text", "text": request["prompt"]}]},
            ]
            inputs = processor.apply_chat_template(
                messages, add_generation_prompt=True, tokenize=True, return_dict=True,
                return_tensors="pt", enable_thinking=False,
            ).to(model.device)  # fmt: skip
            start = time.perf_counter()
            with torch.inference_mode():
                ids = model.generate(
                    **inputs, max_new_tokens=args.max_new_tokens, do_sample=False,
                    prefill_chunk_size=args.prefill_chunk_size,
                )  # fmt: skip
            seconds.append(time.perf_counter() - start)
            new = ids[0, inputs["input_ids"].shape[1] :]
            finish = "stop" if int(new[-1]) in stops else "length"
            row = {"key": request["key"], "model": request["model"],
                   "text": processor.decode(new, skip_special_tokens=True).strip(),
                   "finish_reason": finish}  # fmt: skip
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            print(f"[{n}/{len(todo)}] {inputs['input_ids'].shape[1]} + {len(new)} tokens, "
                  f"{seconds[-1]:.1f} s, {finish}")  # fmt: skip
    for gpu in range(torch.cuda.device_count()):
        print(f"GPU {gpu}: peak {torch.cuda.max_memory_allocated(gpu) / 2**30:.1f} GiB")
    print(f"median {statistics.median(seconds):.1f} s, max {max(seconds):.1f} s per answer")


if __name__ == "__main__":
    main()
