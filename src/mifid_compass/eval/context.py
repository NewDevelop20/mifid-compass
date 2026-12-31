"""Does the context hold the whole paragraph the golden set points to? No LLM involved.

The retrieval metrics count units: an article is found when any of its chunks is. The model
reads chunks, so an article can count as found while the paragraph that answers the question
is missing or cut. For the golden references that name a paragraph ("Article 25(4)"):

- ``paragraph_recall``       share with at least one piece of the paragraph in the context;
- ``full_paragraph_recall``  share with every piece of it;

and for every question ``cut_paragraphs`` (paragraphs shown with a piece missing), ``tokens``
and ``sources``. Language versions of an act count as the same act.

The search runs once (``--save-hits``) and its hits can be reused with any generation
configuration (``--hits``), without the index or the embedding model. The report has the
format of the others, so two of them are compared with ``eval.compare --metrics ...``.

Usage:
    uv run python -m mifid_compass.eval.context --label LABEL [--split dev|test|all]
        [--questions es|original] [--generation-config PATH]
        [--save-hits FILE | --hits FILE] [--ask QUESTION ...]
"""

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from mifid_compass.chunking.structural import Chunk, approx_tokens
from mifid_compass.config import get_settings
from mifid_compass.eval.config import EvalConfig, load_eval_config
from mifid_compass.eval.golden_split import Split, load_split
from mifid_compass.eval.retrieval import Questions, question_for
from mifid_compass.eval.schema import GoldenSet, RelevantUnit
from mifid_compass.eval.withheld import load_full_golden
from mifid_compass.generation.config import GenerationConfig, load_generation_config
from mifid_compass.generation.context import Source, build_sources
from mifid_compass.retrieval.hybrid import Hit

log = logging.getLogger(__name__)


# cited provisions have an infinite score, which JSON writes as null by default
_KEEP_INF = ConfigDict(ser_json_inf_nan="constants")


class SavedHit(BaseModel):
    model_config = _KEEP_INF

    chunk: Chunk
    score: float
    siblings: list[Chunk] = Field(default_factory=list)


class SavedSearch(BaseModel):
    """A question and what the search returned for it."""

    model_config = _KEEP_INF

    id: str
    question: str
    relevant: list[RelevantUnit] = Field(default_factory=list)
    hits: list[SavedHit] = Field(default_factory=list)

    def to_hits(self) -> list[Hit]:
        return [Hit(chunk=h.chunk, score=h.score, siblings=h.siblings) for h in self.hits]


def questions_to_search(
    golden: GoldenSet, questions: Questions, extra: Sequence[str] = ()
) -> list[SavedSearch]:
    out: list[SavedSearch] = []
    for item in golden.items:
        q = question_for(item, questions)
        if item.relevant and q is not None:
            out.append(SavedSearch(id=item.id, question=q[0], relevant=item.relevant))
    out += [SavedSearch(id=f"ask-{n}", question=q) for n, q in enumerate(extra, 1)]
    return out


def pieces_by_paragraph(hits: Sequence[Hit]) -> dict[tuple[str, str, str], set[str]]:
    """(doc_id, unit_id, paragraph) -> ids of all its chunks, for the paragraphs retrieved."""
    out: dict[tuple[str, str, str], set[str]] = {}
    for h in hits:
        for ref in h.chunk.paragraph_refs:
            pieces = [h.chunk, *(c for c in h.siblings if ref in c.paragraph_refs)]
            key = (h.chunk.doc_id, h.chunk.unit_id, ref)
            out.setdefault(key, set()).update(c.chunk_id for c in pieces)
    return out


def paragraph_metrics(
    search: SavedSearch, sources: Sequence[Source], cfg: EvalConfig
) -> dict[str, float]:
    pieces = pieces_by_paragraph(search.to_hits())
    shown = {(s.doc_id, s.unit_id): set(s.chunk_ids) for s in sources}
    partial: set[tuple[str, str, str]] = set()  # (act, unit, paragraph)
    full: set[tuple[str, str, str]] = set()
    cut = 0
    for (doc_id, unit_id, ref), ids in pieces.items():
        found = ids & shown.get((doc_id, unit_id), set())
        if not found:
            continue
        key = (cfg.act_of(doc_id), unit_id, ref)
        partial.add(key)
        if found == ids:
            full.add(key)
        else:
            cut += 1
    out = {
        "cut_paragraphs": float(cut),
        "tokens": float(sum(approx_tokens(s.text) for s in sources)),
        "sources": float(len(sources)),
    }
    # "1.4" is point 4 of paragraph 1: chunks know the paragraph only
    wanted = {(r.act, r.unit_id, r.paragraph.split(".")[0]) for r in search.relevant
              if r.paragraph}  # fmt: skip
    if wanted:
        out["paragraph_recall"] = len(wanted & partial) / len(wanted)
        out["full_paragraph_recall"] = len(wanted & full) / len(wanted)
    return out


def evaluate(
    searches: Sequence[SavedSearch], gcfg: GenerationConfig, cfg: EvalConfig, label: str
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for s in searches:
        sources = build_sources(s.to_hits(), gcfg.context)
        items.append({
            "id": s.id, "metrics": paragraph_metrics(s, sources, cfg),
            "sources": [f"{x.id} {x.doc_id} {x.citation}" for x in sources],
        })  # fmt: skip
    golden = [i["metrics"] for i in items if not i["id"].startswith("ask-")]
    aggregate: dict[str, float] = {"n": float(len(golden))}
    for name in dict.fromkeys(k for m in golden for k in m):
        values = [m[name] for m in golden if name in m]
        aggregate[name] = round(sum(values) / len(values), 4)
        aggregate[f"n_{name}"] = float(len(values))
    return {"label": label, "date": datetime.now(UTC).isoformat(timespec="seconds"),
            "kind": "context", "context": gcfg.context.model_dump(mode="json"),
            "aggregate": aggregate, "items": items}  # fmt: skip


def save_searches(searches: Sequence[SavedSearch], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(s.model_dump_json() + "\n" for s in searches), encoding="utf-8")


def load_searches(path: Path) -> list[SavedSearch]:
    with path.open(encoding="utf-8") as f:
        return [SavedSearch.model_validate_json(line) for line in f if line.strip()]


def run_searches(searches: Sequence[SavedSearch], k: int, cfg: EvalConfig) -> None:
    """Fill `hits` with the retrieval of configs/retrieval.yaml (index and bge-m3 needed)."""
    from mifid_compass.eval.holdout import load_holdout
    from mifid_compass.eval.retrieval import check_no_leakage
    from mifid_compass.generation.pipeline import build_pipeline
    from mifid_compass.retrieval.layered import load_retrieval_config

    settings = get_settings()
    holdout = load_holdout(cfg.holdout_path)
    if holdout is None:
        raise FileNotFoundError(cfg.holdout_path)
    pipeline = build_pipeline(settings, load_retrieval_config(settings.retrieval_config_path))
    try:
        check_no_leakage(pipeline.client, pipeline.collection, holdout)
        for s in searches:
            s.hits = [SavedHit(chunk=h.chunk, score=h.score, siblings=h.siblings)
                      for h in pipeline.retriever(s.question, k)]  # fmt: skip
    finally:
        pipeline.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Paragraph completeness of the LLM context.")
    parser.add_argument("--label", required=True)
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev",
                        help="test only at the end of a phase (ADR 0006)")  # fmt: skip
    parser.add_argument("--questions", choices=["original", "es"], default="es")
    parser.add_argument("--generation-config", type=Path,
                        default=Path("configs/generation.yaml"))  # fmt: skip
    parser.add_argument("--ask", nargs="*", default=(), help="also these questions (no labels)")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--save-hits", type=Path, default=None, help="keep the hits in this file")
    where.add_argument("--hits", type=Path, default=None, help="reuse the hits of this file")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    cfg = load_eval_config(get_settings().eval_config_path)
    gcfg = load_generation_config(args.generation_config)
    if args.hits is not None:
        searches = load_searches(args.hits)
    else:
        golden = load_full_golden(cfg.golden_path)
        if golden is None:
            log.error("missing %s", cfg.golden_path)
            return 1
        split: Split = args.split
        if split != "all":
            frozen = load_split(cfg.golden_split_path)
            if frozen is None:
                log.error("missing %s: run eval.golden_split first", cfg.golden_split_path)
                return 1
            golden = frozen.select(golden, split)
        searches = questions_to_search(golden, args.questions, args.ask)
        run_searches(searches, gcfg.k, cfg)
        if args.save_hits is not None:
            save_searches(searches, args.save_hits)

    report = evaluate(searches, gcfg, cfg, args.label)
    out_dir = cfg.reports_dir / "context"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{report['date'][:10]}_{args.label}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    log.info("%s: %s", args.label, report["aggregate"])
    log.info("report: %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
