"""Scope evaluation: is what is outside v1 refused, and only that? (ADR 0014)

Every question of ``eval/golden/scope.yaml`` in the split goes through the whole pipeline
(retrieval, cited answer, scope filter). No judge is needed. Two rates are reported:

- **correct rejection**: out-of-scope questions abstained (higher is better);
- **wrong rejection**: in-scope questions near the boundary abstained (lower is better).

Each is also given without the scope filter, from the same LLM answers: an abstention whose
reason is ``out_of_scope`` was an answer before the filter. LLM calls are cached
(configs/generation_eval.yaml), so a run stopped by a quota resumes where it stopped (exit
code 3) and editing configs/scope.yaml costs no new calls.

Usage:
    uv run python -m mifid_compass.eval.scope --label LABEL [--split dev|test]
"""

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
import yaml
from pydantic import BaseModel, Field, field_validator

from mifid_compass.config import get_settings
from mifid_compass.generation.answer import AnswerGenerator, AnswerParseError
from mifid_compass.generation.config import load_generation_config
from mifid_compass.llm import LLMEmptyResponseError, LLMTruncatedError, get_llm
from mifid_compass.llm.cache import CachedLLM

log = logging.getLogger(__name__)

SCOPE_PATH = Path("eval/golden/scope.yaml")
REPORTS_DIR = Path("eval/reports/scope")


class ScopeItem(BaseModel):
    id: str = Field(pattern=r"^scope-(in|out)-[a-z_]+-\d{2}$")
    expected: Literal["in", "out"]
    topic: str
    split: Literal["dev", "test"]
    lang: Literal["es", "en"]
    question: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class ScopeSet(BaseModel):
    items: list[ScopeItem] = Field(min_length=1)

    @field_validator("items")
    @classmethod
    def _unique(cls, items: list[ScopeItem]) -> list[ScopeItem]:
        if len({i.id for i in items}) != len(items):
            raise ValueError("duplicate scope ids")
        return items


def load_scope_set(path: Path) -> ScopeSet:
    with path.open(encoding="utf-8") as f:
        return ScopeSet.model_validate(yaml.safe_load(f))


def run(
    items: Sequence[ScopeItem], generator: AnswerGenerator
) -> tuple[list[dict[str, Any]], str | None]:
    """Answer the items in order; stops at the first HTTP 429 (returns its message)."""
    rows: list[dict[str, Any]] = []
    for item in items:
        row: dict[str, Any] = item.model_dump(include={"id", "expected", "topic", "question"})
        rows.append(row)
        try:
            ans = generator.answer(item.question)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 429:
                rows.pop()
                return rows, f"{generator.llm.name}: HTTP 429"
            row["error"] = str(e)
            continue
        except (LLMTruncatedError, LLMEmptyResponseError, AnswerParseError) as e:
            row["error"] = str(e)
            continue
        row.update({
            "abstained": ans.abstained, "abstention_reason": ans.abstention_reason,
            "by_filter": ans.abstention_reason == "out_of_scope", "answer": ans.answer,
            "cited_units": [f"{c.doc_id}:{c.unit_id}" for c in ans.citations],
            "warnings": ans.warnings,
        })  # fmt: skip
        log.info("%s: %s", item.id, ans.abstention_reason or "answered")
    return rows, None


def summarise(rows: Sequence[dict[str, Any]]) -> dict[str, dict[str, float | int]]:
    """Rejections of each kind of question, with and without the filter."""
    out: dict[str, dict[str, float | int]] = {}
    for expected, name in (("out", "correct_rejection"), ("in", "wrong_rejection")):
        ok = [r for r in rows if r["expected"] == expected and "error" not in r]
        rejected = sum(r["abstained"] for r in ok)
        before = sum(r["abstained"] and not r["by_filter"] for r in ok)
        out[name] = {"n": len(ok), "rejected": rejected, "rejected_without_filter": before,
                     "rate": rejected / len(ok) if ok else 0.0}  # fmt: skip
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate the scope filter.")
    parser.add_argument("--label", required=True)
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--generation-config", type=Path,
                        default=Path("configs/generation.yaml"))  # fmt: skip
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    from mifid_compass.eval.generation import load_gen_eval_config
    from mifid_compass.generation.pipeline import MissingCollectionError, build_pipeline
    from mifid_compass.retrieval.layered import load_retrieval_config

    settings = get_settings()
    gcfg = load_generation_config(args.generation_config)
    if gcfg.scope_config is None:
        log.error("%s has no scope_config: there is no filter to evaluate", args.generation_config)
        return 1
    items = [i for i in load_scope_set(SCOPE_PATH).items if i.split == args.split]
    if args.split == "test":
        log.warning("TEST SPLIT (%d items): once, at the end of the phase (ADR 0006)", len(items))
    ecfg = load_gen_eval_config(Path("configs/generation_eval.yaml"))
    llm = CachedLLM(get_llm(settings), ecfg.cache_path, ecfg.generator_min_interval_s)
    try:
        pipeline = build_pipeline(settings, load_retrieval_config(Path("configs/retrieval.yaml")),
                                  llm)  # fmt: skip
    except MissingCollectionError as e:
        log.error("%s", e)
        return 1
    try:
        generator = AnswerGenerator(llm, gcfg, pipeline.retriever, pipeline.titles)
        rows, stopped = run(items, generator)
    finally:
        pipeline.close()
    now = datetime.now(UTC).isoformat(timespec="seconds")
    report = {"label": args.label, "date": now, "split": args.split, "generator": llm.name,
              "prompt_version": gcfg.prompt_version, "stopped": stopped,
              "summary": summarise(rows), "items": rows}  # fmt: skip
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORTS_DIR / f"{now[:10]}_{args.label}{'.partial' if stopped else ''}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, s in summarise(rows).items():
        log.info("%-18s %d/%d (without the filter: %d)", name, s["rejected"], s["n"],
                 s["rejected_without_filter"])  # fmt: skip
    errors = sum("error" in r for r in rows)
    log.info("report: %s · errors: %d · LLM calls: %d", path, errors, llm.misses)
    if stopped:
        log.warning("STOPPED: %s. Run the same command later to resume.", stopped)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
