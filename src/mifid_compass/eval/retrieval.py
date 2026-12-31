"""Retrieval evaluation on the golden set.

For every golden item with relevant units, the question is searched in a collection
(dense, sparse or hybrid), hits are mapped to ``(act, unit_id)`` keys (language versions
of an act count as the same act) and de-duplicated in rank order, and recall@k, hit@k,
nDCG@k (for every k in `k_values`) and MRR are computed at unit level.

Leakage guard: before evaluating, the collection is scrolled for any held-out unit
(doc_id + unit_id of eval/golden/holdout.yaml). If one is indexed, the run aborts - an
index built with ``--no-holdout`` must never be evaluated.

Dev/test (ADR 0006): by default only the dev items of the frozen golden split
(`eval/golden/golden_split.yaml`) are evaluated. ``--split test`` is for the end of a
phase only and logs a warning; ``--split all`` reproduces the Phase 3 runs.

Every metric of the report carries a 95% percentile-bootstrap interval over the items
(`bootstrap` in configs/eval.yaml). Two reports are compared with `eval.compare`.

Outputs a JSON report in ``eval/reports/<date>_<label>.json`` (configuration, per-item
results, aggregates overall / by question language / by source, and their intervals) and
updates ``eval/reports/retrieval_ablation.md``: rows already published are never removed.

Usage:
    uv run python -m mifid_compass.eval.retrieval --mode hybrid [--collection NAME]
        [--label LABEL] [--limit N] [--questions original|es] [--split dev|test|all]
"""

import argparse
import json
import logging
import math
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from qdrant_client import QdrantClient, models

from mifid_compass.config import get_settings
from mifid_compass.eval.config import Bootstrap, EvalConfig, load_eval_config
from mifid_compass.eval.golden_split import Split, load_split
from mifid_compass.eval.holdout import load_holdout
from mifid_compass.eval.metrics import aggregate, first_hit_rank, item_metrics
from mifid_compass.eval.schema import GoldenItem, GoldenSet, Holdout
from mifid_compass.eval.stats import bootstrap_ci
from mifid_compass.eval.withheld import load_full_golden
from mifid_compass.index import store
from mifid_compass.index.embedder import BGEM3Embedder, Embedder, HashingEmbedder
from mifid_compass.ingest.manifest import Layer
from mifid_compass.llm import LLM, get_llm
from mifid_compass.retrieval.bilingual import QueryTranslator
from mifid_compass.retrieval.citations import CitationLookup
from mifid_compass.retrieval.graph import GraphExpander
from mifid_compass.retrieval.hybrid import Hit, SearchMode
from mifid_compass.retrieval.layered import (
    RerankPosition,
    RetrievalConfig,
    Strategy,
    load_retrieval_config,
    retrieve,
)
from mifid_compass.retrieval.rerank import CrossEncoderReranker, Reranker

log = logging.getLogger(__name__)

Questions = Literal["original", "es"]
UnitKey = tuple[str, str]  # (act, unit_id)

ABLATION_COLUMNS = (
    "| label | split | chunker | mode | strategy | n "
    "| R@5 | R@10 | MRR | nDCG@10 | p50 ms | fecha |"
)
ABLATION_HEADER = (
    "# Retrieval ablation\n\n"
    "Unit-level retrieval metrics on the golden set (held-out ESMA / CNMV Q&As), one row per\n"
    "run of `python -m mifid_compass.eval.retrieval`. A run adds or updates its own row; the\n"
    "rows of runs whose JSON report is not on this machine (they are not in git) are kept.\n"
    "Each metric: mean [95% bootstrap interval over the items]. `split`: dev / test of\n"
    "`eval/golden/golden_split.yaml` (ADR 0006); `all` = the whole golden set (Phase 3).\n"
    "`strategy`: layered retrieval and reranking of configs/retrieval.yaml (ADR 0007);\n"
    "`p50 ms`: median retrieval latency per query (embedding + search + rerank, CPU).\n"
    "Compare two runs with `python -m mifid_compass.eval.compare A.json B.json`.\n\n"
    f"{ABLATION_COLUMNS}\n"
    "|---|---|---|---|---|---|---|---|---|---|---|---|\n"
)


class LeakageError(RuntimeError):
    """A held-out unit is indexed in the collection being evaluated."""


# --- leakage guard ----------------------------------------------------------------------------


def find_leaked_units(client: QdrantClient, collection: str, holdout: Holdout) -> list[str]:
    """`doc_id:unit_id` of every held-out or excluded-only unit found in the collection."""
    leaked: list[str] = []
    for doc_id, unit_ids in holdout.excluded_units().items():
        if not unit_ids:
            continue
        flt = models.Filter(
            must=[
                models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id)),
                models.FieldCondition(key="unit_id", match=models.MatchAny(any=list(unit_ids))),
            ]
        )
        offset = None
        while True:
            points, offset = client.scroll(
                collection,
                scroll_filter=flt,
                limit=256,
                offset=offset,
                with_payload=["unit_id"],
                with_vectors=False,
            )
            leaked.extend(f"{doc_id}:{(p.payload or {})['unit_id']}" for p in points)
            if offset is None:
                break
    return sorted(set(leaked))


def check_no_leakage(client: QdrantClient, collection: str, holdout: Holdout) -> None:
    leaked = find_leaked_units(client, collection, holdout)
    if leaked:
        shown = ", ".join(leaked[:10]) + (" ..." if len(leaked) > 10 else "")
        raise LeakageError(
            f"collection {collection!r} contains {len(leaked)} held-out units ({shown}). "
            "It was built with --no-holdout or before the holdout last changed: rebuild it with "
            "`python -m mifid_compass.index.build` (the holdout is applied by default)."
        )


def detect_chunker(client: QdrantClient, collection: str) -> str:
    points, _ = client.scroll(collection, limit=1, with_payload=["chunk_id"], with_vectors=False)
    if not points:
        return "unknown"
    return (
        "fixed" if ":fixed#" in str((points[0].payload or {}).get("chunk_id", "")) else "structural"
    )


# --- evaluation -------------------------------------------------------------------------------


def question_for(item: GoldenItem, questions: Questions) -> tuple[str, str] | None:
    """(question, language) to search, or None if the item has no question in that language."""
    if questions == "original":
        return item.question, item.question_lang
    if item.question_lang == "es":
        return item.question, "es"
    return (item.question_es, "es") if item.question_es else None


def ranked_units(hits: Sequence[Hit], cfg: EvalConfig) -> list[UnitKey]:
    """Hits -> (act, unit_id), de-duplicated in rank order."""
    out: list[UnitKey] = []
    seen: set[UnitKey] = set()
    for h in hits:
        key = (cfg.act_of(h.chunk.doc_id), h.chunk.unit_id)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def source_of(item: GoldenItem) -> str:
    return "esma" if item.source_doc.startswith("esma") else "cnmv"


def evaluate(
    client: QdrantClient,
    collection: str,
    embedder: Embedder,
    golden: GoldenSet,
    holdout: Holdout,
    cfg: EvalConfig,
    mode: SearchMode = SearchMode.HYBRID,
    questions: Questions = "original",
    limit: int | None = None,
    label: str = "run",
    split: Split = "all",
    retrieval: RetrievalConfig | None = None,
    reranker: Reranker | None = None,
    llm: LLM | None = None,
) -> dict[str, Any]:
    """Run the evaluation and return the report (does not write it).

    `golden` must already be restricted to `split` (`GoldenSplit.select`); `split` is
    recorded in the report.
    """
    check_no_leakage(client, collection, holdout)
    depth = cfg.retrieve_depth
    rcfg = retrieval or RetrievalConfig()
    # cited provisions: used by the retrieval when enabled; always used to tag the items
    # whose question cites a provision, so two runs can be compared on that subset
    lookup = CitationLookup(cfg.acts, rcfg.citations.max_chunks_per_unit)
    translator = (
        QueryTranslator(llm, rcfg.bilingual.cache_path)
        if rcfg.bilingual.enabled and llm is not None
        else None
    )
    expander = (
        GraphExpander.from_config(rcfg.expansion, rcfg.citations.acts_config)
        if rcfg.expansion.enabled
        else None
    )
    latencies: list[float] = []
    mixes: list[dict[str, float]] = []
    items_out: list[dict[str, Any]] = []
    per_item: list[dict[str, float]] = []
    groups: dict[str, dict[str, list[dict[str, float]]]] = {
        "lang": {},
        "source": {},
        "citation": {},
    }
    started = time.perf_counter()

    candidates = [i for i in golden.items if i.relevant]
    if limit is not None:
        candidates = candidates[:limit]
    skipped = 0
    for item in candidates:
        q = question_for(item, questions)
        if q is None:
            skipped += 1
            continue
        query, lang = q
        relevant = {(r.act, r.unit_id) for r in item.relevant}
        t0 = time.perf_counter()
        hits = retrieve(client, collection, embedder, query, rcfg, k=depth, mode=mode,
                        reranker=reranker, citations=lookup, expander=expander,
                        translator=translator)  # fmt: skip
        cites = bool(lookup.cited(query))
        latencies.append((time.perf_counter() - t0) * 1000)
        ranked = ranked_units(hits, cfg)
        mix = layer_mix(hits, rcfg, 10)
        mixes.append(mix)
        m = item_metrics(ranked, relevant, cfg.k_values)
        per_item.append(m)
        groups["lang"].setdefault(lang, []).append(m)
        groups["source"].setdefault(source_of(item), []).append(m)
        groups["citation"].setdefault("cites" if cites else "no_cites", []).append(m)
        items_out.append(
            {
                "id": item.id,
                "source": source_of(item),
                "lang": lang,
                "question": query,
                "relevant": sorted(f"{a}:{u}" for a, u in relevant),
                "top10": [f"{a}:{u}" for a, u in ranked[:10]],
                "first_hit_rank": first_hit_rank(ranked, relevant),
                "metrics": m,
                "latency_ms": round(latencies[-1], 1),
                "cites_provision": cites,
                "layer_mix@10": mix,
            }
        )

    return {
        "label": label,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "config": {
            "collection": collection,
            "chunker": detect_chunker(client, collection),
            "mode": mode.value,
            "questions": questions,
            "embedder": embedder.name,
            "k_values": cfg.k_values,
            "retrieve_depth": depth,
            "limit": limit,
            "seed": cfg.seed,
            "split": split,
            "strategy": rcfg.describe(),
            "retrieval": rcfg.model_dump(mode="json"),
            "reranker": reranker.name if reranker is not None and rcfg.rerank.enabled else None,
            "llm": llm.name if llm is not None and rcfg.bilingual.enabled else None,
            "bootstrap": cfg.bootstrap.model_dump(),
            "items_evaluated": len(per_item),
            "items_skipped_no_question": skipped,
            "items_without_relevant": sum(1 for i in golden.items if not i.relevant),
            "seconds": round(time.perf_counter() - started, 2),
        },
        "aggregate": aggregate(per_item),
        "by_lang": {k: aggregate(v) for k, v in sorted(groups["lang"].items())},
        "by_source": {k: aggregate(v) for k, v in sorted(groups["source"].items())},
        "by_citation": {k: aggregate(v) for k, v in sorted(groups["citation"].items())},
        "latency_ms": latency_summary(latencies),
        "layer_mix@10": {
            g: round(sum(m[g] for m in mixes) / len(mixes), 3) for g in (mixes[0] if mixes else {})
        },
        "ci": {
            "aggregate": _ci(per_item, cfg.bootstrap),
            "by_lang": {k: _ci(v, cfg.bootstrap) for k, v in sorted(groups["lang"].items())},
            "by_source": {k: _ci(v, cfg.bootstrap) for k, v in sorted(groups["source"].items())},
            "by_citation": {
                k: _ci(v, cfg.bootstrap) for k, v in sorted(groups["citation"].items())
            },
        },
        "items": items_out,
    }


def layer_mix(hits: Sequence[Hit], rcfg: RetrievalConfig, k: int) -> dict[str, float]:
    """Diagnostic: units of each layer group in the top-k units (ADR 0007), whether any
    unit of the group is there (`has_<group>` = 1.0 / 0.0), units of each layer
    (`layer_<layer>`) and Spanish units (`lang_es`), to measure the language skew."""
    seen: set[tuple[str, str]] = set()
    counts = {g: 0.0 for g in rcfg.groups}
    layers = {f"layer_{la.value}": 0.0 for la in Layer}
    spanish = 0.0
    for h in hits:
        key = (h.chunk.doc_id, h.chunk.unit_id)
        if key in seen:
            continue
        seen.add(key)
        if len(seen) > k:
            break
        counts[rcfg.group_of(h.chunk.layer)] += 1
        layers[f"layer_{h.chunk.layer}"] = layers.get(f"layer_{h.chunk.layer}", 0.0) + 1
        spanish += h.chunk.language == "es"
    return {**counts, **{f"has_{g}": float(n > 0) for g, n in counts.items()}, **layers,
            "lang_es": spanish}  # fmt: skip


def latency_summary(latencies: Sequence[float]) -> dict[str, float]:
    if not latencies:
        return {}
    ordered = sorted(latencies)

    def pct(q: float) -> float:
        return round(ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)], 1)

    return {"p50": pct(0.5), "p95": pct(0.95), "mean": round(sum(ordered) / len(ordered), 1)}


def _ci(per_item: Sequence[dict[str, float]], boot: Bootstrap) -> dict[str, list[float]]:
    return bootstrap_ci(per_item, boot.resamples, boot.seed, boot.confidence)


# --- outputs ----------------------------------------------------------------------------------


def write_report(report: dict[str, Any], reports_dir: Path) -> Path:
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"{report['date'][:10]}_{report['label']}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def _num(x: float, digits: int) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


def ablation_cell(report: dict[str, Any], key: str, boot: Bootstrap) -> str:
    """'0,238 [0,17-0,31]': the mean and its bootstrap interval (computed if not stored)."""
    agg = report["aggregate"]
    if key not in agg:
        return "–"
    ci = report.get("ci", {}).get("aggregate", {}).get(key)
    if ci is None:  # reports from before ADR 0006
        per_item = [i["metrics"] for i in report["items"]]
        ci = _ci(per_item, boot).get(key)
    if ci is None:
        return _num(agg[key], 3)
    return f"{_num(agg[key], 3)} [{_num(ci[0], 2)}-{_num(ci[1], 2)}]"


def ablation_row(report: dict[str, Any], boot: Bootstrap) -> str:
    c = report["config"]
    latency = report.get("latency_ms", {})
    p50 = f"{latency['p50']:.0f}" if "p50" in latency else "–"
    cells = [ablation_cell(report, k, boot) for k in ("recall@5", "recall@10", "mrr", "ndcg@10")]
    return (
        f"| {report['label']} | {c.get('split', 'all')} | {c['chunker']} | {c['mode']} | "
        f"{c.get('strategy', 'baseline')} | {report['aggregate']['n']} | {' | '.join(cells)} | "
        f"{p50} | {report['date'][:10]} |"
    )


def load_reports(reports_dir: Path) -> list[dict[str, Any]]:
    """Every retrieval report of the directory, oldest first."""
    reports = []
    for path in sorted(reports_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and {"label", "aggregate", "items", "config"} <= set(data):
            reports.append(data)
    return sorted(reports, key=lambda r: (r["date"], r["label"]))


def _row_key(row: str) -> tuple[str, str]:
    """(label, date) of a table row: together they name its JSON report."""
    cells = [c.strip() for c in row.strip().strip("|").split("|")]
    return cells[0], cells[-1]


def published_rows(path: Path) -> dict[tuple[str, str], str]:
    """Rows of an existing ablation table, in order.

    Raises if the table has other columns: its rows cannot be merged, and overwriting them
    would lose results.
    """
    if not path.exists():
        return {}
    table = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.startswith("|")]
    if not table:
        return {}
    if table[0] != ABLATION_COLUMNS:
        raise ValueError(f"{path} has other columns: migrate it by hand to keep its rows")
    return {_row_key(row): row for row in table[2:]}


def write_ablation(reports_dir: Path, boot: Bootstrap) -> Path:
    """Merge the JSON reports of `reports_dir` into retrieval_ablation.md.

    The JSON reports are not committed, so each machine only has its own: a published row
    without a local report is kept as it is. A row with one is recomputed in place, and new
    rows go at the end, oldest first.
    """
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / "retrieval_ablation.md"
    rows = published_rows(path)
    for report in load_reports(reports_dir):
        row = ablation_row(report, boot)
        rows[_row_key(row)] = row
    path.write_text(ABLATION_HEADER + "".join(f"{r}\n" for r in rows.values()), encoding="utf-8")
    return path


# --- CLI --------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate retrieval on the golden set.")
    parser.add_argument(
        "--mode", type=SearchMode, choices=list(SearchMode), default=SearchMode.HYBRID
    )
    parser.add_argument("--collection", default=None, help="default: MIFID_QDRANT_COLLECTION")
    parser.add_argument("--label", default=None, help="default: <chunker>-<mode>-<questions>")
    parser.add_argument("--limit", type=int, default=None, help="evaluate only the first N items")
    parser.add_argument("--questions", choices=["original", "es"], default="original")
    parser.add_argument("--embedder", choices=["bge-m3", "hashing"], default="bge-m3")
    parser.add_argument("--config", type=Path, default=None, help="default: configs/eval.yaml")
    parser.add_argument("--retrieval-config", type=Path, default=Path("configs/retrieval.yaml"))
    parser.add_argument("--strategy", choices=[s.value for s in Strategy], default=None,
                        help="override the strategy of --retrieval-config")  # fmt: skip
    parser.add_argument("--rerank", action=argparse.BooleanOptionalAction, default=None,
                        help="override rerank.enabled")  # fmt: skip
    parser.add_argument("--rerank-n", type=int, default=None, help="override rerank.top_n")
    parser.add_argument("--bilingual", action=argparse.BooleanOptionalAction, default=None,
                        help="override bilingual.enabled")  # fmt: skip
    parser.add_argument("--expansion", action=argparse.BooleanOptionalAction, default=None,
                        help="override expansion.enabled (reference graph)")  # fmt: skip
    parser.add_argument("--expand-seeds", type=int, default=None)
    parser.add_argument("--expand-max", type=int, default=None)
    parser.add_argument("--citations", action=argparse.BooleanOptionalAction, default=None,
                        help="override citations.enabled (lookup of cited provisions)")  # fmt: skip
    parser.add_argument("--rerank-max-length", type=int, default=None,
                        help="override rerank.max_length (tokens)")  # fmt: skip
    parser.add_argument("--rerank-position", choices=[p.value for p in RerankPosition],
                        default=None)  # fmt: skip
    parser.add_argument(
        "--split", choices=["dev", "test", "all"], default="dev",
        help="golden items to evaluate (default dev; test only at the end of a phase)",
    )  # fmt: skip
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    settings = get_settings()
    cfg = load_eval_config(args.config or settings.eval_config_path)
    golden, holdout = load_full_golden(cfg.golden_path), load_holdout(cfg.holdout_path)
    if golden is None or holdout is None:
        log.error(
            "missing %s or %s: run eval.split and eval.golden first",
            cfg.holdout_path,
            cfg.golden_path,
        )
        return 1
    split: Split = args.split
    if split != "all":
        frozen = load_split(cfg.golden_split_path)
        if frozen is None:
            log.error("missing %s: run eval.golden_split first", cfg.golden_split_path)
            return 1
        golden = frozen.select(golden, split)
    if split == "test":
        log.warning("=" * 78)
        log.warning(
            "EVALUATING ON THE TEST SPLIT (%d items). ADR 0006: only once, at the end",
            len(golden.items),
        )
        log.warning("of a phase, on the configuration chosen on dev. Do not tune on these numbers.")
        log.warning("=" * 78)
    collection = args.collection or settings.qdrant_collection
    client = store.connect(settings.qdrant_url, settings.qdrant_path)
    if not client.collection_exists(collection):
        log.error("collection %r does not exist: build it with index.build", collection)
        return 1
    embedder: Embedder = (
        HashingEmbedder() if args.embedder == "hashing" else BGEM3Embedder(settings.embedding_model)
    )
    rcfg = load_retrieval_config(args.retrieval_config)
    rerank_over: dict[str, Any] = {}
    if args.rerank is not None:
        rerank_over["enabled"] = args.rerank
    if args.rerank_n is not None:
        rerank_over["top_n"] = args.rerank_n
    if args.rerank_max_length is not None:
        rerank_over["max_length"] = args.rerank_max_length
    if args.rerank_position is not None:
        rerank_over["position"] = args.rerank_position
    rcfg = RetrievalConfig.model_validate({
        **rcfg.model_dump(), **({"strategy": args.strategy} if args.strategy else {}),
        "rerank": {**rcfg.rerank.model_dump(), **rerank_over},
        "expansion": {**rcfg.expansion.model_dump(), **{k: v for k, v in (
            ("enabled", args.expansion), ("seeds", args.expand_seeds),
            ("max_added", args.expand_max)) if v is not None}},
        "bilingual": {**rcfg.bilingual.model_dump(),
                      **({"enabled": args.bilingual} if args.bilingual is not None else {})},
        "citations": {**rcfg.citations.model_dump(),
                      **({"enabled": args.citations} if args.citations is not None else {})},
    })  # fmt: skip
    reranker: Reranker | None = None
    if rcfg.rerank.enabled:
        reranker = CrossEncoderReranker(settings.reranker_model,
                                        max_length=rcfg.rerank.max_length,
                                        batch_size=rcfg.rerank.batch_size)  # fmt: skip
    label = args.label or (
        f"{detect_chunker(client, collection)}-{args.mode.value}-{rcfg.describe()}-{split}"
    )
    try:
        report = evaluate(
            client,
            collection,
            embedder,
            golden,
            holdout,
            cfg,
            mode=args.mode,
            questions=args.questions,
            limit=args.limit,
            label=label,
            split=split,
            retrieval=rcfg,
            reranker=reranker,
            llm=get_llm(settings) if rcfg.bilingual.enabled else None,
        )
    except LeakageError as exc:
        log.error("%s", exc)
        return 2
    path = write_report(report, cfg.reports_dir)
    table = write_ablation(cfg.reports_dir, cfg.bootstrap)
    a = report["aggregate"]
    log.info(
        "%s: n=%d R@5=%.3f R@10=%.3f MRR=%.3f nDCG@10=%.3f",
        label,
        a["n"],
        a.get("recall@5", 0),
        a.get("recall@10", 0),
        a["mrr"] if a["n"] else 0,
        a.get("ndcg@10", 0),
    )
    for group, values in (("lang", report["by_lang"]), ("source", report["by_source"]),
                          ("citation", report["by_citation"])):  # fmt: skip
        for name, agg in values.items():
            log.info(
                "  %s=%s: n=%d R@10=%.3f MRR=%.3f",
                group,
                name,
                agg["n"],
                agg.get("recall@10", 0),
                agg.get("mrr", 0),
            )
    lat = report["latency_ms"]
    log.info("  latency per query: p50=%.0f ms p95=%.0f ms · layer mix@10 %s",
             lat.get("p50", 0), lat.get("p95", 0), report["layer_mix@10"])  # fmt: skip
    log.info("report: %s · table: %s", path, table)
    client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
