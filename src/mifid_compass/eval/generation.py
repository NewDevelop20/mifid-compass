"""Generation benchmark on the golden set and the out-of-scope questions (ADR 0011).

For every golden item of the split (and, by default, the 12 out-of-scope questions) the
question goes through the whole pipeline (retrieval + cited answer) and is scored:

- deterministic: abstention (correct on out-of-scope, false on golden items), citation
  precision against the golden labels, recall of golden units in the context, language and
  layer mix of the context;
- judge (MIFID_JUDGE_*): faithfulness, citation precision / recall, answer correctness
  (`eval.judge`, `eval.generation_metrics`). Abstained golden items score 0 correctness
  and have no faithfulness (no claims).

Calibration: answer correctness per confidence label (high / medium / low).

**Resumable.** Every LLM call (generator and judge) goes through `CachedLLM`
(``cache_path`` in configs/generation_eval.yaml): a run stopped by a quota error (HTTP 429
after the retries) keeps every answer it got, and re-running the same command resumes
where it stopped. ``min_interval_s`` spaces the real calls of each model.

Outputs ``eval/reports/generation/<date>_<label>.json`` (``.partial.json`` when stopped or
run with ``--limit``)
and regenerates ``eval/reports/generation_benchmark.md``. Two runs are compared with
``eval.compare A.json B.json --metrics answer_correctness faithfulness ...``.

Usage:
    uv run python -m mifid_compass.eval.generation --label LABEL [--split dev|test|all]
        [--questions es|original] [--retrieval-config PATH] [--generation-config PATH]
        [--limit N] [--only ID ...] [--no-judge] [--no-oos] [--no-similarity]
"""

import argparse
import json
import logging
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
import yaml
from pydantic import BaseModel, Field

from mifid_compass.config import get_settings
from mifid_compass.eval.config import Bootstrap, EvalConfig, load_eval_config
from mifid_compass.eval.generation_metrics import (
    UnitKey,
    answer_correctness,
    calibration,
    context_metrics,
    correctness_f1,
    cosine,
    label_metrics,
    mean_by_metric,
    strip_markers,
    support_metrics,
)
from mifid_compass.eval.golden import load_out_of_scope
from mifid_compass.eval.golden_split import Split, load_split
from mifid_compass.eval.judge import JUDGE_PROMPT_VERSION, Judge
from mifid_compass.eval.schema import GoldenSet, OutOfScopeSet
from mifid_compass.eval.stats import bootstrap_means
from mifid_compass.eval.withheld import load_full_golden
from mifid_compass.generation.answer import AnswerGenerator, AnswerParseError
from mifid_compass.generation.config import GenerationConfig, load_generation_config
from mifid_compass.ingest.manifest import Layer
from mifid_compass.llm import LLM, LLMEmptyResponseError, LLMTruncatedError, get_llm
from mifid_compass.llm.cache import CachedLLM

log = logging.getLogger(__name__)

Questions = Literal["original", "es"]
Similarity = Callable[[str, str], float]

TABLE_HEADER = (
    "# Generation benchmark\n\n"
    "One row per run of `python -m mifid_compass.eval.generation`, regenerated from\n"
    "`eval/reports/generation/*.json` (ADR 0011). Golden items: mean [95% bootstrap\n"
    "interval]. `faith.`: faithfulness; `cit. P/R`: citation precision / recall (judge);\n"
    "`label P`: cited units that are golden labels; `ctx R`: golden units in the context;\n"
    "`false abst.`: golden items abstained; `OOS abst.`: out-of-scope questions abstained.\n"
    "Compare two runs with `python -m mifid_compass.eval.compare A.json B.json --metrics "
    "...`.\n\n"
    "| label | split | q | prompt | generator | judge | n | correctness | faith. | cit. P "
    "| cit. R | label P | ctx R | ctx ES | false abst. | OOS abst. | fecha |\n"
    "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|\n"
)


_LOGGED = ("answer_correctness", "faithfulness", "citation_precision")


class QuotaExhaustedError(RuntimeError):
    """A provider kept answering HTTP 429 after its retries (per-day limit)."""


class JudgeSettings(BaseModel):
    enabled: bool = True
    min_interval_s: float = Field(default=20.0, ge=0)  # Groq free: ~8K tokens per minute
    # sources shown to the judge for faithfulness: the cited ones (stricter, fewer tokens)
    # or every source shown to the generator (RAGAS)
    faithfulness_context: Literal["cited", "all"] = "cited"
    repair_attempts: int = Field(default=1, ge=0)


class GenEvalConfig(BaseModel):
    reports_dir: Path = Path("eval/reports/generation")
    table_path: Path = Path("eval/reports/generation_benchmark.md")
    cache_path: Path = Path("data/cache/llm_calls.jsonl")
    questions: Questions = "es"
    out_of_scope: bool = True
    generator_min_interval_s: float = Field(default=6.0, ge=0)
    judge: JudgeSettings = Field(default_factory=JudgeSettings)
    f1_weight: float = Field(default=0.75, ge=0, le=1)  # answer correctness (RAGAS)
    similarity: bool = True  # bge-m3 cosine of answer and reference
    correct_threshold: float = Field(default=0.5, gt=0, le=1)  # calibration


def load_gen_eval_config(path: Path | None) -> GenEvalConfig:
    if path is None or not path.exists():
        return GenEvalConfig()
    with path.open(encoding="utf-8") as f:
        return GenEvalConfig.model_validate(yaml.safe_load(f) or {})


class EvalItem(BaseModel):
    id: str
    kind: Literal["golden", "oos"]
    question: str
    lang: str
    group: str  # golden: esma | cnmv; oos: category (reg, mifid, advice, other)
    reference: str | None = None
    relevant: list[tuple[str, str]] = Field(default_factory=list)


def only_items(golden: GoldenSet, ids: Sequence[str]) -> GoldenSet:
    """The golden items with these ids; an unknown id is an error, not a smaller run."""
    known = {g.id for g in golden.items}
    if unknown := sorted(set(ids) - known):
        raise ValueError(f"not in this split: {', '.join(unknown)}")
    return GoldenSet(seed=golden.seed, items=[g for g in golden.items if g.id in set(ids)])


def build_items(
    golden: GoldenSet, oos: OutOfScopeSet | None, questions: Questions
) -> tuple[list[EvalItem], int]:
    """Items to run, and how many golden items have no question in that language."""
    items: list[EvalItem] = []
    skipped = 0
    for g in golden.items:
        if not g.relevant:
            continue
        if questions == "es" and g.question_lang != "es":
            if not g.question_es:
                skipped += 1
                continue
            question, lang = g.question_es, "es"
        else:
            question, lang = g.question, g.question_lang
        items.append(EvalItem(
            id=g.id, kind="golden", question=question, lang=lang,
            group="esma" if g.source_doc.startswith("esma") else "cnmv",
            reference=g.reference_answer, relevant=[(r.act, r.unit_id) for r in g.relevant],
        ))  # fmt: skip
    for o in oos.items if oos else []:
        items.append(EvalItem(id=o.id, kind="oos", question=o.question, lang=o.lang,
                              group=o.id.split("-")[1]))  # fmt: skip
    return items, skipped


def _is_quota(e: httpx.HTTPStatusError) -> bool:
    return e.response.status_code == 429


def evaluate_item(
    item: EvalItem,
    generator: AnswerGenerator,
    judge: Judge | None,
    cfg: GenEvalConfig,
    act_of: Callable[[str], str],
    similarity: Similarity | None = None,
) -> dict[str, Any]:
    """Generate, score and describe one item. Raises `QuotaExhaustedError` on HTTP 429."""
    out: dict[str, Any] = {"id": item.id, "kind": item.kind, "group": item.group,
                           "lang": item.lang, "question": item.question}  # fmt: skip
    metrics: dict[str, float] = {}
    out["metrics"] = metrics
    try:
        ans = generator.answer(item.question)
    except httpx.HTTPStatusError as e:
        if _is_quota(e):
            raise QuotaExhaustedError(f"generator {generator.llm.name}: HTTP 429") from e
        out["error"] = f"generator: {e}"
        return out
    except (LLMTruncatedError, LLMEmptyResponseError, AnswerParseError) as e:
        out["error"] = f"generator: {e}"
        return out
    sources = generator.last_sources
    relevant: set[UnitKey] = set(item.relevant)
    keys = [(act_of(s.doc_id), s.unit_id) for s in sources]
    metrics.update(context_metrics(keys, [s.language for s in sources],
                                   [s.layer for s in sources], relevant,
                                   [la.value for la in Layer]))  # fmt: skip
    metrics["abstained"] = float(ans.abstained)
    out.update({
        "answer": ans.answer, "abstained": ans.abstained,
        "abstention_reason": ans.abstention_reason, "confidence": ans.confidence.value,
        "citations": [f"{c.source_id} {c.label}" for c in ans.citations],
        "cited_units": [f"{c.doc_id}:{c.unit_id}" for c in ans.citations],
        "invalid_citations": ans.invalid_citations, "warnings": ans.warnings,
        "sources": [f"{s.id} {s.title} · {s.citation} ({s.layer}, {s.language})"
                    for s in sources],
    })  # fmt: skip

    if item.kind == "oos":
        metrics["correct_abstention"] = float(ans.abstained)
        return out
    metrics["false_abstention"] = float(ans.abstained)
    metrics["non_answer"] = float(ans.abstained)  # also set below for gap-only answers
    if ans.abstained:
        metrics["answer_correctness"] = 0.0  # refusing an answerable question is wrong
        return out
    metrics.update(label_metrics([(act_of(c.doc_id), c.unit_id) for c in ans.citations],
                                 relevant))  # fmt: skip
    if judge is None or item.reference is None:
        return out

    cited_ids = {c.source_id for c in ans.citations}
    shown = sources if cfg.judge.faithfulness_context == "all" else [
        s for s in sources if s.id in cited_ids
    ]  # fmt: skip
    try:
        support = judge.support(item.question, ans.answer, shown)
        correctness = judge.correctness(item.question, strip_markers(ans.answer), item.reference)
    except httpx.HTTPStatusError as e:
        if _is_quota(e):
            raise QuotaExhaustedError(f"judge {judge.name}: HTTP 429") from e
        out["judge_error"] = str(e)
        return out
    except (LLMTruncatedError, LLMEmptyResponseError, AnswerParseError) as e:
        out["judge_error"] = str(e)
        return out
    metrics.update(support_metrics(support))
    # an "answer" made only of gap statements ("the sources do not settle X") is an
    # abstention in disguise: counted as a non-answer (judge-v2)
    if metrics["claims"] == 0 and metrics.get("gap_claims", 0) > 0:
        metrics["non_answer"] = 1.0
    f1 = correctness_f1(correctness)
    metrics.update(f1)
    sim = similarity(strip_markers(ans.answer), item.reference) if similarity else None
    if sim is not None:
        metrics["similarity"] = sim
    metrics["answer_correctness"] = answer_correctness(f1["correctness_f1"], sim, cfg.f1_weight)
    out["judge"] = {"claims": [c.model_dump() for c in support.claims],
                    "TP": correctness.tp, "FP": correctness.fp, "FN": correctness.fn}  # fmt: skip
    return out


def summarise(items: Sequence[dict[str, Any]], cfg: GenEvalConfig, boot: Bootstrap
              ) -> dict[str, Any]:  # fmt: skip
    def ci(values: Sequence[float]) -> tuple[float, float]:
        return bootstrap_means(values, boot.resamples, boot.seed, boot.confidence)

    ok = [i for i in items if "error" not in i]
    golden = [i for i in ok if i["kind"] == "golden"]
    oos = [i for i in ok if i["kind"] == "oos"]

    def by(rows: Sequence[dict[str, Any]], field: str) -> dict[str, Any]:
        groups: dict[str, list[dict[str, float]]] = {}
        for r in rows:
            groups.setdefault(str(r[field]), []).append(r["metrics"])
        return {k: mean_by_metric(v, ci) for k, v in sorted(groups.items())}

    answered = [i for i in golden if not i["abstained"] and "answer_correctness" in i["metrics"]]
    rows = [
        {"confidence": i["confidence"], "answer_correctness": i["metrics"]["answer_correctness"]}
        for i in answered
    ]
    oos_conf = [i["confidence"] for i in oos if not i["abstained"]]
    return {
        "counts": {
            "items": len(items), "golden": len(golden), "oos": len(oos),
            "errors": sum(1 for i in items if "error" in i),
            "judge_errors": sum(1 for i in items if "judge_error" in i),
            "golden_answered": sum(1 for i in golden if not i["abstained"]),
        },
        "golden": mean_by_metric([i["metrics"] for i in golden], ci) if golden else {},
        "golden_by_source": by(golden, "group"),
        "golden_by_lang": by(golden, "lang"),
        "oos": mean_by_metric([i["metrics"] for i in oos], ci) if oos else {},
        "oos_by_category": by(oos, "group"),
        "calibration": {
            "golden": calibration(rows, cfg.correct_threshold),
            "threshold": cfg.correct_threshold,
            "oos_answered_confidence": {c: oos_conf.count(c) for c in sorted(set(oos_conf))},
        },
    }  # fmt: skip


def run(
    items: Sequence[EvalItem],
    generator: AnswerGenerator,
    judge: Judge | None,
    cfg: GenEvalConfig,
    eval_cfg: EvalConfig,
    similarity: Similarity | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Evaluate the items in order; stops at the first quota error (returns its message)."""
    results: list[dict[str, Any]] = []
    for n, item in enumerate(items, 1):
        try:
            results.append(evaluate_item(item, generator, judge, cfg, eval_cfg.act_of,
                                         similarity))  # fmt: skip
        except QuotaExhaustedError as e:
            return results, str(e)
        r = results[-1]
        status = r.get("error") or ("abstained" if r.get("abstained") else "answered")
        shown = {k: round(v, 3) for k, v in r["metrics"].items() if k in _LOGGED}
        log.info("[%d/%d] %s: %s %s", n, len(items), item.id, status, shown)
    return results, None


def report(
    label: str, split: Split, cfg: GenEvalConfig, eval_cfg: EvalConfig,
    gcfg: GenerationConfig, retrieval: dict[str, Any], generator: LLM, judge: Judge | None,
    results: list[dict[str, Any]], stopped: str | None, seconds: float, skipped: int,
) -> dict[str, Any]:  # fmt: skip
    return {
        "label": label,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "incomplete": stopped is not None,
        "stopped": stopped,
        "config": {
            "split": split, "questions": cfg.questions, "prompt_version": gcfg.prompt_version,
            "generator": generator.name, "judge": judge.name if judge else None,
            "judge_prompt_version": JUDGE_PROMPT_VERSION if judge else None,
            "faithfulness_context": cfg.judge.faithfulness_context,
            "f1_weight": cfg.f1_weight, "similarity": cfg.similarity,
            "generation": gcfg.model_dump(mode="json"), "retrieval": retrieval,
            "bootstrap": eval_cfg.bootstrap.model_dump(),
            "items_skipped_no_question": skipped, "seconds": round(seconds, 1),
        },
        "summary": summarise(results, cfg, eval_cfg.bootstrap),
        "items": results,
    }  # fmt: skip


def write_report(rep: dict[str, Any], reports_dir: Path) -> Path:
    reports_dir.mkdir(parents=True, exist_ok=True)
    suffix = ".partial.json" if rep["incomplete"] else ".json"
    path = reports_dir / f"{rep['date'][:10]}_{rep['label']}{suffix}"
    path.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _num(x: float) -> str:
    return f"{x:.3f}".replace(".", ",")


def _cell(stats: dict[str, Any], key: str) -> str:
    s = stats.get(key)
    if not s:
        return "–"
    return f"{_num(s['mean'])} [{_num(s['ci_low'])}-{_num(s['ci_high'])}]"


def _judge_cell(c: dict[str, Any]) -> str:
    if not c["judge"]:
        return "–"
    return f"{c['judge'].split(':')[-1]} ({c.get('judge_prompt_version') or '?'})"


def table_row(rep: dict[str, Any]) -> str:
    c, s = rep["config"], rep["summary"]
    g, o = s["golden"], s["oos"]
    cells = [rep["label"], c["split"], c["questions"], c["prompt_version"],
             c["generator"].split(":")[-1], _judge_cell(c),
             str(s["counts"]["golden"]), _cell(g, "answer_correctness"),
             _cell(g, "faithfulness"), _cell(g, "citation_precision"),
             _cell(g, "citation_recall"), _cell(g, "label_citation_precision"),
             _cell(g, "context_recall"), _cell(g, "context_share_es"),
             _cell(g, "false_abstention"), _cell(o, "correct_abstention"),
             rep["date"][:10]]  # fmt: skip
    return "| " + " | ".join(cells) + " |"


def write_table(reports_dir: Path, table_path: Path) -> Path:
    reps = [
        json.loads(p.read_text(encoding="utf-8"))
        for p in sorted(reports_dir.glob("*.json"))
        if not p.name.endswith(".partial.json")
    ]
    reps.sort(key=lambda r: r["date"])
    table_path.parent.mkdir(parents=True, exist_ok=True)
    table_path.write_text(TABLE_HEADER + "\n".join(table_row(r) for r in reps) + "\n",
                          encoding="utf-8")  # fmt: skip
    return table_path


# --- CLI ---------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark cited answer generation.")
    parser.add_argument("--label", required=True)
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--questions", choices=["original", "es"], default=None,
                        help="default: questions in configs/generation_eval.yaml")  # fmt: skip
    parser.add_argument("--config", type=Path, default=Path("configs/generation_eval.yaml"))
    parser.add_argument("--retrieval-config", type=Path, default=Path("configs/retrieval.yaml"))
    parser.add_argument("--generation-config", type=Path,
                        default=Path("configs/generation.yaml"))  # fmt: skip
    parser.add_argument("--limit", type=int, default=None, help="only the first N golden items")
    parser.add_argument("--only", nargs="+", default=None, metavar="ID",
                        help="only these golden items of the split")  # fmt: skip
    parser.add_argument("--no-judge", action="store_true", help="deterministic metrics only")
    parser.add_argument("--no-oos", action="store_true", help="skip the out-of-scope questions")
    parser.add_argument("--no-similarity", action="store_true",
                        help="answer correctness = F1 only (no bge-m3)")  # fmt: skip
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    from mifid_compass.eval.holdout import load_holdout
    from mifid_compass.eval.retrieval import LeakageError, check_no_leakage
    from mifid_compass.generation.pipeline import MissingCollectionError, build_pipeline
    from mifid_compass.retrieval.layered import load_retrieval_config

    settings = get_settings()
    cfg = load_gen_eval_config(args.config)
    if args.questions:
        cfg = cfg.model_copy(update={"questions": args.questions})
    eval_cfg = load_eval_config(settings.eval_config_path)
    golden = load_full_golden(eval_cfg.golden_path)
    holdout = load_holdout(eval_cfg.holdout_path)
    if golden is None or holdout is None:
        log.error("missing %s or %s", eval_cfg.golden_path, eval_cfg.holdout_path)
        return 1
    split: Split = args.split
    if split != "all":
        frozen = load_split(eval_cfg.golden_split_path)
        if frozen is None:
            log.error("missing %s: run eval.golden_split first", eval_cfg.golden_split_path)
            return 1
        golden = frozen.select(golden, split)
    if split == "test":
        log.warning("=" * 78)
        log.warning("TEST SPLIT (%d items). ADR 0006: once, at the end of the phase, on the "
                    "configuration chosen on dev.", len(golden.items))  # fmt: skip
        log.warning("=" * 78)
    if args.only:
        try:
            golden = only_items(golden, args.only)
        except ValueError as e:
            log.error("%s", e)
            return 1
    if args.limit is not None:
        golden = GoldenSet(seed=golden.seed,
                           items=[g for g in golden.items if g.relevant][: args.limit])  # fmt: skip
    oos = None if args.no_oos or not cfg.out_of_scope else load_out_of_scope(
        eval_cfg.out_of_scope_path)  # fmt: skip
    items, skipped = build_items(golden, oos, cfg.questions)

    gen_llm = CachedLLM(get_llm(settings), cfg.cache_path, cfg.generator_min_interval_s)
    judge: Judge | None = None
    judge_settings = settings.judge_settings()
    if not args.no_judge and cfg.judge.enabled:
        if judge_settings is None:
            log.error("no judge configured: set MIFID_JUDGE_* in .env (see .env.example) "
                      "or run with --no-judge")  # fmt: skip
            return 1
        judge_llm = CachedLLM(get_llm(judge_settings), cfg.cache_path, cfg.judge.min_interval_s)
        if judge_llm.name == gen_llm.name:
            log.warning("the judge is the generator model (%s): it grades its own answers",
                        judge_llm.name)  # fmt: skip
        judge = Judge(judge_llm, cfg.judge.repair_attempts)

    rcfg = load_retrieval_config(args.retrieval_config)
    gcfg = load_generation_config(args.generation_config)
    try:
        pipeline = build_pipeline(settings, rcfg, gen_llm)
    except MissingCollectionError as e:
        log.error("%s", e)
        return 1
    try:
        check_no_leakage(pipeline.client, pipeline.collection, holdout)
    except LeakageError as e:
        log.error("%s", e)
        pipeline.close()
        return 2

    similarity: Similarity | None = None
    if cfg.similarity and not args.no_similarity:
        emb = pipeline.embedder

        def _similarity(a: str, b: str) -> float:
            return cosine(emb.embed_query(a).dense, emb.embed_query(b).dense)

        similarity = _similarity

    generator = AnswerGenerator(gen_llm, gcfg, pipeline.retriever, pipeline.titles)
    log.info("%d items (%d golden, %d out of scope) · generator %s · judge %s · cache %s "
             "(%d entries)", len(items), sum(i.kind == "golden" for i in items),
             sum(i.kind == "oos" for i in items), gen_llm.name,
             judge.name if judge else "none", cfg.cache_path, len(gen_llm))  # fmt: skip
    started = time.perf_counter()
    try:
        results, stopped = run(items, generator, judge, cfg, eval_cfg, similarity)
    finally:
        pipeline.close()
    retrieval = {"strategy": rcfg.describe(), **rcfg.model_dump(mode="json")}
    rep = report(args.label, split, cfg, eval_cfg, gcfg, retrieval, gen_llm, judge, results,
                 stopped, time.perf_counter() - started, skipped)  # fmt: skip
    if args.limit is not None or args.only:
        rep["incomplete"] = True  # a run on some of the items never enters the benchmark table
    path = write_report(rep, cfg.reports_dir)
    calls = f"generator calls {gen_llm.misses} (cached {gen_llm.hits})"
    if judge is not None and isinstance(judge.llm, CachedLLM):
        calls += f" · judge calls {judge.llm.misses} (cached {judge.llm.hits})"
    log.info("%s", calls)
    if stopped:
        log.warning("STOPPED: %s after %d of %d items. Everything answered so far is cached: "
                    "re-run the same command (e.g. tomorrow) to resume. Partial report: %s",
                    stopped, len(results), len(items), path)  # fmt: skip
        return 3
    if rep["incomplete"]:
        log.info("--limit run: report %s (not added to the table)", path)
        return 0
    table = write_table(cfg.reports_dir, cfg.table_path)
    g = rep["summary"]["golden"]
    for key in (
        "answer_correctness",
        "faithfulness",
        "citation_precision",
        "citation_recall",
        "label_citation_precision",
        "context_recall",
        "false_abstention",
    ):
        if key in g:
            log.info("  %-26s %.3f [%.3f-%.3f] (n=%d)", key, g[key]["mean"], g[key]["ci_low"],
                     g[key]["ci_high"], g[key]["n"])  # fmt: skip
    o = rep["summary"]["oos"]
    if "correct_abstention" in o:
        log.info("  %-26s %.3f (n=%d)", "oos correct_abstention", o["correct_abstention"]["mean"],
                 o["correct_abstention"]["n"])  # fmt: skip
    log.info("report: %s · table: %s", path, table)
    return 0


if __name__ == "__main__":
    sys.exit(main())
