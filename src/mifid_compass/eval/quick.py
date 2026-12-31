"""Quick evaluation on ten fixed dev questions, for CI (configs/quick_eval.yaml).

Default: retrieval only, no LLM and no keys. It fails (exit 1) when recall@10 or MRR fall
below the configured floor. With ``--generation`` the same questions are also answered and
judged: ten items are too few to gate on a mean, so that part only fails on broken answers
(errors, or citations of sources that do not exist) and reports the metrics.

A Markdown summary is printed, and appended to ``$GITHUB_STEP_SUMMARY`` when it is set.

Usage:
    uv run python -m mifid_compass.eval.quick [--generation]
"""

import argparse
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from mifid_compass.config import get_settings
from mifid_compass.eval.config import EvalConfig, load_eval_config
from mifid_compass.eval.golden_split import GoldenSplit, load_split
from mifid_compass.eval.holdout import load_holdout
from mifid_compass.eval.schema import GoldenSet
from mifid_compass.eval.withheld import load_full_golden

log = logging.getLogger(__name__)


class QuickConfig(BaseModel):
    questions: Literal["original", "es"] = "es"
    items: list[str] = Field(min_length=1)
    min_recall_at_10: float = Field(ge=0, le=1)
    min_mrr: float = Field(ge=0, le=1)


def load_quick_config(path: Path) -> QuickConfig:
    with path.open(encoding="utf-8") as f:
        return QuickConfig.model_validate(yaml.safe_load(f))


def select(golden: GoldenSet, split: GoldenSplit, ids: Sequence[str]) -> GoldenSet:
    """The quick items; refuses ids that are unknown or outside dev (ADR 0006)."""
    if outside := sorted(set(ids) - set(split.dev)):
        raise ValueError(f"quick items outside the dev split: {outside}")
    items = [i for i in golden.items if i.id in set(ids) and i.relevant]
    if len(items) != len(ids):
        raise ValueError("some quick items are repeated, missing or have no relevant unit")
    return golden.model_copy(update={"items": items})


def retrieval_failures(aggregate: Mapping[str, float], cfg: QuickConfig) -> list[str]:
    floors = {"recall@10": cfg.min_recall_at_10, "mrr": cfg.min_mrr}
    return [f"{k} {aggregate[k]:.3f} < {v:.3f}" for k, v in floors.items() if aggregate[k] < v]


def generation_failures(items: Sequence[Mapping[str, Any]]) -> list[str]:
    out = []
    for i in items:
        if error := i.get("error") or i.get("judge_error"):
            out.append(f"{i['id']}: {error}")
        elif i["invalid_citations"]:
            out.append(f"{i['id']}: cites missing sources {i['invalid_citations']}")
    return out


def markdown(title: str, metrics: Mapping[str, float], failures: Sequence[str]) -> str:
    rows = "\n".join(f"| {k} | {v:.3f} |" for k, v in metrics.items())
    status = "\n".join(f"- ❌ {f}" for f in failures) or "✅ no failures"
    return f"### {title}\n\n| metric | value |\n|---|---|\n{rows}\n\n{status}\n"


def publish(text: str) -> None:
    print(text)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a", encoding="utf-8") as f:
            f.write(text + "\n")


def _retrieval(golden: GoldenSet, cfg: QuickConfig, ecfg: EvalConfig) -> list[str]:
    from mifid_compass.eval.retrieval import evaluate
    from mifid_compass.index import store
    from mifid_compass.index.embedder import BGEM3Embedder
    from mifid_compass.retrieval.layered import load_retrieval_config

    settings = get_settings()
    holdout = load_holdout(ecfg.holdout_path)
    if holdout is None:
        raise FileNotFoundError(ecfg.holdout_path)
    rcfg = load_retrieval_config(Path("configs/retrieval.yaml"))
    client = store.connect(settings.qdrant_url, settings.qdrant_path)
    try:
        report = evaluate(client, settings.qdrant_collection,
                          BGEM3Embedder(settings.embedding_model), golden, holdout, ecfg,
                          questions=cfg.questions, label="quick", split="dev",
                          retrieval=rcfg)  # fmt: skip
    finally:
        client.close()
    agg = report["aggregate"]
    failures = retrieval_failures(agg, cfg)
    publish(markdown(f"Quick retrieval evaluation (n = {agg['n']})",
                     {k: agg[k] for k in ("recall@5", "recall@10", "mrr")}, failures))  # fmt: skip
    return failures


def _generation(golden: GoldenSet, cfg: QuickConfig, ecfg: EvalConfig) -> list[str]:
    from mifid_compass.eval.generation import build_items, load_gen_eval_config, run, summarise
    from mifid_compass.eval.judge import Judge
    from mifid_compass.generation.answer import AnswerGenerator
    from mifid_compass.generation.config import load_generation_config
    from mifid_compass.generation.pipeline import build_pipeline
    from mifid_compass.llm import get_llm
    from mifid_compass.llm.cache import CachedLLM
    from mifid_compass.retrieval.layered import load_retrieval_config

    settings = get_settings()
    gen_cfg = load_gen_eval_config(Path("configs/generation_eval.yaml"))
    judge_settings = settings.judge_settings()
    if judge_settings is None:
        return ["no judge configured (MIFID_JUDGE_*)"]
    llm = CachedLLM(get_llm(settings), gen_cfg.cache_path, gen_cfg.generator_min_interval_s)
    judge_llm = CachedLLM(get_llm(judge_settings), gen_cfg.cache_path,
                          gen_cfg.judge.min_interval_s)  # fmt: skip
    items, _ = build_items(golden, None, cfg.questions)
    pipeline = build_pipeline(settings, load_retrieval_config(Path("configs/retrieval.yaml")), llm)
    try:
        generator = AnswerGenerator(
            llm, load_generation_config(Path("configs/generation.yaml")), pipeline.retriever,
            pipeline.titles,
        )  # fmt: skip
        results, stopped = run(items, generator, Judge(judge_llm, gen_cfg.judge.repair_attempts),
                               gen_cfg, ecfg)  # fmt: skip
    finally:
        pipeline.close()
    failures = generation_failures(results)
    if stopped:
        failures.append(f"stopped after {len(results)} of {len(items)} items: {stopped}")
    summary = summarise(results, gen_cfg, ecfg.bootstrap)["golden"]
    keys = ("answer_correctness", "faithfulness", "citation_precision", "false_abstention")
    publish(markdown(f"Quick generation evaluation (n = {len(results)}, F1-only correctness)",
                     {k: summary[k]["mean"] for k in keys if k in summary}, failures))  # fmt: skip
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Quick evaluation on ten dev questions.")
    parser.add_argument("--config", type=Path, default=Path("configs/quick_eval.yaml"))
    parser.add_argument("--generation", action="store_true",
                        help="also answer and judge the questions (needs LLM keys)")  # fmt: skip
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = load_quick_config(args.config)
    ecfg = load_eval_config(get_settings().eval_config_path)
    golden, split = load_full_golden(ecfg.golden_path), load_split(ecfg.golden_split_path)
    if golden is None or split is None:
        log.error("missing %s or %s", ecfg.golden_path, ecfg.golden_split_path)
        return 1
    golden = select(golden, split, cfg.items)
    failures = _retrieval(golden, cfg, ecfg)
    if args.generation:
        failures += _generation(golden, cfg, ecfg)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
