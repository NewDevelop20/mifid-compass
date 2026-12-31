"""Measure a model that runs on another machine (free GPU notebook), through the LLM cache.

The benchmarks read every completion from `CachedLLM` when it is there. So an open model does
not need an endpoint, nor the repository or any key on the GPU machine:

    export     runs the retrieval here and writes the prompts missing from the cache
    (GPU)      scripts/generate_offline.py answers them
    import     adds the answers to the cache
    benchmark  eval.generation / eval.scope with that model name: every call is a cache hit

A reply that is not valid JSON gets a repair turn, whose prompt depends on that reply: run
`export` again after `import`, until it writes 0 prompts.

Only dev questions are exported unless `--split test` is given (once, ADR 0006). The export
holds source texts, some of them without a redistribution licence (CNMV): keep it private.

Usage:
    uv run python -m mifid_compass.eval.offline export --model Qwen/Qwen3.5-9B
    uv run python -m mifid_compass.eval.offline import data/offline/responses.jsonl
"""

import argparse
import json
import logging
import re
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

from pydantic import BaseModel

from mifid_compass.config import get_settings
from mifid_compass.generation.answer import AnswerGenerator, AnswerParseError
from mifid_compass.llm import TRUNCATED, Completion, LLMTruncatedError
from mifid_compass.llm.cache import CachedLLM, cache_key

log = logging.getLogger(__name__)

OFFLINE_DIR = Path("data/offline")


class OfflineRequest(BaseModel):
    """One prompt to answer; `key` is its cache key, which also depends on the model."""

    key: str
    model: str  # cache name: openai_compatible:<model id>
    system: str
    prompt: str


class OfflineResponse(BaseModel):
    key: str
    model: str
    text: str
    finish_reason: str


class PendingError(RuntimeError):
    """The prompt is not in the cache: it has been recorded for the offline run."""


class RecordingLLM:
    """Behind `CachedLLM`: records each prompt that is not cached instead of answering it."""

    def __init__(self, model: str) -> None:
        self.name = cache_name(model)
        self.requests: dict[str, OfflineRequest] = {}

    def chat(self, prompt: str, system: str | None = None, json_mode: bool = False) -> Completion:
        key = cache_key(self.name, prompt, system, json_mode)
        self.requests[key] = OfflineRequest(
            key=key, model=self.name, system=system or "", prompt=prompt
        )
        raise PendingError(key)

    def complete(self, prompt: str, system: str | None = None) -> str:
        return self.chat(prompt, system).text


def cache_name(model: str) -> str:
    """Name the benchmarks give this model with MIFID_LLM_PROVIDER=openai_compatible."""
    return f"openai_compatible:{model}"


def collect(
    questions: Iterable[str], generator: AnswerGenerator, recorder: RecordingLLM
) -> list[OfflineRequest]:
    """Prompts still to be answered; questions whose calls are all cached add nothing."""
    for question in questions:
        try:
            generator.answer(question)
        except PendingError:
            continue
        except (AnswerParseError, LLMTruncatedError) as e:
            log.warning("no usable answer after the repair turn (%s): %s", e, question)
    return list(recorder.requests.values())


def import_responses(
    lines: Iterable[str], cache_path: Path, keep_truncated: bool = False
) -> tuple[int, int, list[OfflineResponse]]:
    """Append the new answers to the cache: (added, already there, truncated).

    A truncated answer is only stored with `keep_truncated`: the benchmark then counts it as
    an error of the generator. Use it when the model loops, as greedy decoding will repeat it.
    """
    responses = [OfflineResponse.model_validate_json(line) for line in lines if line.strip()]
    known: set[str] = set()
    if cache_path.exists():
        with cache_path.open(encoding="utf-8") as f:
            known = {json.loads(line)["key"] for line in f if line.strip()}
    added = present = 0
    truncated: list[OfflineResponse] = []
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with cache_path.open("a", encoding="utf-8") as f:
        for r in responses:
            if r.finish_reason == TRUNCATED:
                truncated.append(r)
                if not keep_truncated:  # as in CachedLLM
                    continue
            if r.key in known:
                present += 1
            else:
                known.add(r.key)
                f.write(json.dumps(r.model_dump(), ensure_ascii=False) + "\n")
                added += 1
    return added, present, truncated


def _slug(model: str) -> str:
    return re.sub(r"[^a-z0-9.]+", "-", model.lower()).strip("-")


def _questions(split: str) -> list[str]:
    """Questions of the two benchmarks: golden and out-of-scope, and the scope questions."""
    from mifid_compass.eval.config import load_eval_config
    from mifid_compass.eval.generation import build_items, load_gen_eval_config
    from mifid_compass.eval.golden import load_out_of_scope
    from mifid_compass.eval.golden_split import load_split
    from mifid_compass.eval.scope import SCOPE_PATH, load_scope_set
    from mifid_compass.eval.withheld import load_full_golden

    ecfg = load_eval_config(get_settings().eval_config_path)
    golden, frozen = load_full_golden(ecfg.golden_path), load_split(ecfg.golden_split_path)
    if golden is None or frozen is None:
        raise SystemExit(f"missing {ecfg.golden_path} or {ecfg.golden_split_path}")
    cfg = load_gen_eval_config(Path("configs/generation_eval.yaml"))
    items, _ = build_items(
        frozen.select(golden, "test" if split == "test" else "dev"),
        load_out_of_scope(ecfg.out_of_scope_path),
        cfg.questions,
    )
    scope = [i.question for i in load_scope_set(SCOPE_PATH).items if i.split == split]
    return list(dict.fromkeys([i.question for i in items] + scope))


def _export(model: str, split: str, generation_config: Path, cache_path: Path) -> int:
    from mifid_compass.generation.config import load_generation_config
    from mifid_compass.generation.pipeline import MissingCollectionError, build_pipeline
    from mifid_compass.retrieval.layered import load_retrieval_config

    if split == "test":
        log.warning("TEST SPLIT: once, at the end of the phase (ADR 0006)")
    questions = _questions(split)
    recorder = RecordingLLM(model)
    llm = CachedLLM(recorder, cache_path)
    try:
        pipeline = build_pipeline(
            get_settings(), load_retrieval_config(Path("configs/retrieval.yaml"))
        )
    except MissingCollectionError as e:
        log.error("%s", e)
        return 1
    try:
        gcfg = load_generation_config(generation_config)
        generator = AnswerGenerator(llm, gcfg, pipeline.retriever, pipeline.titles)
        requests = collect(questions, generator, recorder)
    finally:
        pipeline.close()
    OFFLINE_DIR.mkdir(parents=True, exist_ok=True)
    path = OFFLINE_DIR / f"requests_{_slug(model)}_{gcfg.prompt_version}_{split}.jsonl"
    path.write_text("".join(r.model_dump_json() + "\n" for r in requests), encoding="utf-8")
    log.info("%d questions, %d prompts to answer: %s", len(questions), len(requests), path)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    from mifid_compass.eval.generation import load_gen_eval_config

    parser = argparse.ArgumentParser(description="Benchmark a model run on another machine.")
    sub = parser.add_subparsers(dest="command", required=True)
    export = sub.add_parser("export", help="write the prompts missing from the cache")
    export.add_argument("--model", required=True, help="model id, e.g. Qwen/Qwen3.5-9B")
    export.add_argument("--split", choices=["dev", "test"], default="dev")
    export.add_argument("--generation-config", type=Path, default=Path("configs/generation.yaml"))
    imp = sub.add_parser("import", help="add the answers to the cache")
    imp.add_argument("responses", type=Path)
    imp.add_argument("--keep-truncated", action="store_true",
                     help="store truncated answers, which count as errors")  # fmt: skip
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    cache_path = load_gen_eval_config(Path("configs/generation_eval.yaml")).cache_path
    if args.command == "export":
        return _export(args.model, args.split, args.generation_config, cache_path)
    with args.responses.open(encoding="utf-8") as f:
        added, present, truncated = import_responses(f, cache_path, args.keep_truncated)
    log.info("%d answers added to %s, %d already there", added, cache_path, present)
    for r in truncated:
        action = "stored as an error" if args.keep_truncated else "not cached"
        log.warning("truncated, %s: %s", action, r.key)
    return 0


if __name__ == "__main__":
    sys.exit(main())
