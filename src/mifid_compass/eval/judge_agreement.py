"""Judge validation: agreement between the LLM judge and a human on a sample of claims.

An LLM judge is itself a model with biases (leniency, verbosity). Before trusting
faithfulness, a sample of its claim verdicts is labelled by hand and compared:

    # 1. export a blind sample (the judge's verdicts go to a sidecar file, not the CSV)
    uv run python -m mifid_compass.eval.judge_agreement export \
        eval/reports/generation/<date>_<label>.json -n 20
    # 2. fill the `human_supported` column (yes / no) of the CSV, checking the cited
    #    provisions; leave it empty to skip a row
    # 3. agreement, Cohen's kappa and the confusion matrix
    uv run python -m mifid_compass.eval.judge_agreement score eval/reports/judge_sample_<label>.csv

``export --with-sources`` (needs the local index) adds ``cited_sources_text``: the text of
the sources the judge was shown, rebuilt by re-running the report's own retrieval and
context configuration. A text is written only when it is provably the one the judge got:
the rebuilt support prompt must be a key of the LLM cache (`llm.cache.cache_key`), which
holds every prompt the judge received. Otherwise the cell says the text could not be
recovered; no other text is substituted.

When the index has changed since the run (re-ranked or removed units), the texts are
rebuilt instead from the parsed corpus (`corpus_sources_texts`): each source listed in the
report (title, citation, layer, language) is matched to its chunks and joined as the
context builder does, and the same cache check decides whether the text is exact.

Only factual claims are sampled (gap statements are not scored, judge-v2). The judge's
verdict for a claim is "supported" when any source shown to it supports the claim (the
faithfulness verdict). The sample is seeded, so the same report gives the same sample.
"""

import argparse
import csv
import itertools
import json
import random
import re
import sys
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from mifid_compass.chunking.structural import Chunk, approx_tokens
from mifid_compass.eval.judge import SYSTEM as JUDGE_SYSTEM
from mifid_compass.eval.judge import support_prompt
from mifid_compass.generation.config import ContextMode, GenerationConfig
from mifid_compass.generation.context import Source, _cut, build_sources
from mifid_compass.llm.cache import cache_key
from mifid_compass.retrieval.hybrid import Hit

FIELDS = ["row", "item_id", "question", "answer", "cited_sources", "claim", "human_supported"]
SOURCES_FIELD = "cited_sources_text"
EXCEL_CELL_LIMIT = 32_767
NOT_RECOVERED = (
    "No se ha podido recuperar el texto exacto que recibió el juez para esta "
    "respuesta (el índice o la configuración han cambiado desde la ejecución): "
    "consulta las fuentes citadas en el documento original."
)
TRUNCATED = "\n[... texto recortado al límite de una celda de Excel ...]"
Retriever = Callable[[str, int], list[Hit]]
YES, NO = {"yes", "y", "si", "sí", "1", "true"}, {"no", "n", "0", "false"}


def sample_claims(report: dict[str, Any], n: int, seed: int = 0) -> list[dict[str, Any]]:
    """Up to `n` factual claims of the answered golden items, seeded."""
    pool: list[dict[str, Any]] = []
    for item in report["items"]:
        claims = item.get("judge", {}).get("claims", [])
        for c in claims:
            if c.get("gap"):
                continue
            pool.append({
                "item_id": item["id"], "question": item["question"],
                "answer": item.get("answer", ""),
                "cited_sources": " | ".join(item.get("citations", [])),
                "claim": c["claim"], "judge_supported": bool(c.get("supported_by")),
            })  # fmt: skip
    rng = random.Random(seed)
    chosen = rng.sample(pool, min(n, len(pool)))
    for i, row in enumerate(chosen, 1):
        row["row"] = i
    return chosen


def _render(sources: Sequence[Source]) -> str:
    text = "\n\n".join(f"[{s.id}] {s.title} · {s.citation}\n{s.text}" for s in sources)
    if len(text) > EXCEL_CELL_LIMIT:
        text = text[: EXCEL_CELL_LIMIT - len(TRUNCATED)] + TRUNCATED
    return text


def judge_sources_texts(
    report: dict[str, Any],
    item_ids: Collection[str],
    retriever: Retriever,
    titles: Mapping[str, str],
    cached_keys: Collection[str],
) -> dict[str, str]:
    """item id -> text of the sources the judge was shown, or `NOT_RECOVERED`.

    Retrieval and context are re-run with the report's generation config; the result is
    kept only if the judge's support prompt rebuilt from it is in the LLM cache.
    """
    cfg = report["config"]
    gcfg = GenerationConfig.model_validate(cfg["generation"])
    judge_name = cfg["judge"]
    by_id = {item["id"]: item for item in report["items"]}
    out: dict[str, str] = {}
    for item_id in dict.fromkeys(item_ids):
        item = by_id[item_id]
        sources = build_sources(retriever(item["question"], gcfg.k), gcfg.context, titles)
        cited = {c.split(" ", 1)[0] for c in item.get("citations", [])}
        shown = sources if cfg.get("faithfulness_context") == "all" else [
            s for s in sources if s.id in cited
        ]  # fmt: skip
        key = cache_key(judge_name, support_prompt(item["question"], item["answer"], shown),
                        JUDGE_SYSTEM, True)  # fmt: skip
        out[item_id] = _render(shown) if key in cached_keys else NOT_RECOVERED
    return out


_SOURCE_LINE = re.compile(r"^(S\d+) (.*?) · (.*) \(([\w-]+), ([\w-]+)\)$")
MAX_VARIANTS = 64


def _unit_variants(
    sid: str, title: str, citation: str, layer: str, language: str,
    chunks: Sequence[Chunk], titles: Mapping[str, str], mode: ContextMode,
) -> list[Source]:  # fmt: skip
    """Candidate sources for one line of a report's ``sources`` list."""
    docs = {d for d, t in titles.items() if t == title}
    pool = [c for c in chunks if (c.doc_id in docs or c.regulation == title or c.doc_id == title)
            and c.layer == layer and c.language == language]  # fmt: skip
    wanted = citation.split("; ")
    out: list[Source] = []
    for (doc_id, unit_id), group in itertools.groupby(
        sorted(pool, key=lambda c: (c.doc_id, c.unit_id)), key=lambda c: (c.doc_id, c.unit_id)
    ):
        unit = list(group)
        if mode is ContextMode.PARENTS:
            options = [[c] for c in unit if c.citation == citation]
        else:
            per_citation = [[c for c in unit if c.citation == w] for w in wanted]
            if not all(per_citation):
                continue
            options = [list(p) for p in itertools.product(*per_citation)]
        for chosen in options:
            bodies = list(dict.fromkeys(c.body.strip() for c in chosen if c.body.strip()))
            out.append(Source(id=sid, doc_id=doc_id, unit_id=unit_id, citation=citation,
                              title=title, layer=layer, language=language,
                              text="\n[...]\n".join(bodies)))  # fmt: skip
    return out


def corpus_sources_texts(
    report: dict[str, Any],
    item_ids: Collection[str],
    chunks: Sequence[Chunk],
    titles: Mapping[str, str],
    cached_keys: Collection[str],
) -> dict[str, str]:
    """item id -> text of the sources the judge was shown, rebuilt from the chunks of the
    parsed corpus (not from retrieval), or `NOT_RECOVERED` if no rebuild is in the cache."""
    cfg = report["config"]
    gcfg = GenerationConfig.model_validate(cfg["generation"])
    by_id = {item["id"]: item for item in report["items"]}
    out: dict[str, str] = {}
    for item_id in dict.fromkeys(item_ids):
        item = by_id[item_id]
        out[item_id] = NOT_RECOVERED
        cited = {c.split(" ", 1)[0] for c in item.get("citations", [])}
        variants: list[list[Source]] = []
        for line in item.get("sources", []):
            m = _SOURCE_LINE.match(line)
            if m is None:
                break
            sid = m.group(1)
            if cfg.get("faithfulness_context") != "all" and sid not in cited:
                continue
            g = m.groups()
            options = _unit_variants(g[0], g[1], g[2], g[3], g[4], chunks, titles,
                                     gcfg.context.mode)  # fmt: skip
            if sid == "S1":  # only the first source can have been cut to the budget
                for o in options:
                    if approx_tokens(o.text) > gcfg.context.max_tokens:
                        o.text = _cut(o.text, gcfg.context.max_tokens)
            if not options:
                break
            variants.append(options)
        else:
            for n, shown in enumerate(itertools.product(*variants)):
                if n == MAX_VARIANTS:
                    break
                prompt = support_prompt(item["question"], item["answer"], list(shown))
                if cache_key(cfg["judge"], prompt, JUDGE_SYSTEM, True) in cached_keys:
                    out[item_id] = _render(list(shown))
                    break
    return out


def cached_keys(cache_path: Path) -> set[str]:
    keys: set[str] = set()
    with cache_path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                keys.add(json.loads(line)["key"])
    return keys


def export(
    report_path: Path, out_dir: Path, n: int, seed: int,
    texts: Callable[[dict[str, Any], list[str]], dict[str, str]] | None = None,
) -> tuple[Path, Path]:  # fmt: skip
    """Blind CSV + sidecar. With `texts` (item ids -> source texts) the CSV gets the
    `cited_sources_text` column and a ``_sources`` suffix, so the plain sample is kept."""
    report = json.loads(report_path.read_text(encoding="utf-8"))
    rows = sample_claims(report, n, seed)
    fields = FIELDS
    suffix = ""
    if texts is not None:
        by_item = texts(report, [r["item_id"] for r in rows])
        for r in rows:
            r[SOURCES_FIELD] = by_item[r["item_id"]]
        fields = [*FIELDS[:5], SOURCES_FIELD, *FIELDS[5:]]
        suffix = "_sources"
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"judge_sample_{report['label']}{suffix}.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:  # BOM: opens in Excel
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow({**r, "human_supported": ""})
    sidecar = csv_path.with_suffix(".judge.json")
    sidecar.write_text(json.dumps({str(r["row"]): r["judge_supported"] for r in rows},
                                  indent=2), encoding="utf-8")  # fmt: skip
    return csv_path, sidecar


def _label(value: str) -> bool | None:
    v = value.strip().lower()
    if v in YES:
        return True
    if v in NO:
        return False
    return None


def agreement(pairs: Sequence[tuple[bool, bool]]) -> dict[str, float]:
    """(human, judge) pairs -> agreement, Cohen's kappa and the confusion counts."""
    n = len(pairs)
    if not n:
        raise ValueError("no labelled rows")
    tp = sum(1 for h, j in pairs if h and j)
    tn = sum(1 for h, j in pairs if not h and not j)
    fp = sum(1 for h, j in pairs if not h and j)  # judge says supported, human does not
    fn = sum(1 for h, j in pairs if h and not j)
    observed = (tp + tn) / n
    p_h, p_j = (tp + fn) / n, (tp + fp) / n
    expected = p_h * p_j + (1 - p_h) * (1 - p_j)
    kappa = (observed - expected) / (1 - expected) if expected < 1 else 1.0
    return {"n": float(n), "agreement": round(observed, 4), "kappa": round(kappa, 4),
            "both_supported": float(tp), "both_unsupported": float(tn),
            "judge_lenient": float(fp), "judge_strict": float(fn)}  # fmt: skip


def score(csv_path: Path) -> dict[str, float]:
    verdicts = json.loads(csv_path.with_suffix(".judge.json").read_text(encoding="utf-8"))
    pairs: list[tuple[bool, bool]] = []
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            human = _label(row.get("human_supported", ""))
            if human is not None:
                pairs.append((human, bool(verdicts[str(row["row"])])))
    return agreement(pairs)


def _pipeline_texts(
    cache: Path | None,
) -> Callable[[dict[str, Any], list[str]], dict[str, str]]:
    """Source texts from the local index, with the retrieval config stored in the report."""

    def texts(report: dict[str, Any], item_ids: list[str]) -> dict[str, str]:
        from mifid_compass.config import get_settings
        from mifid_compass.eval.generation import load_gen_eval_config
        from mifid_compass.generation.pipeline import build_pipeline
        from mifid_compass.retrieval.layered import RetrievalConfig

        cache_path = cache or load_gen_eval_config(Path("configs/generation_eval.yaml")).cache_path
        settings = get_settings()
        keys = cached_keys(cache_path)
        rcfg = RetrievalConfig.model_validate(report["config"]["retrieval"])
        pipeline = build_pipeline(settings, rcfg)
        try:
            out = judge_sources_texts(report, item_ids, pipeline.retriever, pipeline.titles,
                                      keys)  # fmt: skip
        finally:
            pipeline.close()
        missing = [i for i, t in out.items() if t == NOT_RECOVERED]
        if missing:
            out.update(corpus_sources_texts(report, missing, _corpus_chunks(settings),
                                            pipeline.titles, keys))  # fmt: skip
        return out

    return texts


def _corpus_chunks(settings: Any) -> list[Chunk]:
    """Every chunk of the parsed documents (no holdout: units are chunked independently)."""
    from transformers import AutoTokenizer

    from mifid_compass.chunking.structural import chunk_document
    from mifid_compass.index.build import load_documents

    tokenizer = AutoTokenizer.from_pretrained(settings.embedding_model)

    def count(text: str) -> int:
        return len(tokenizer(text, add_special_tokens=False, verbose=False)["input_ids"])

    return [c for doc in load_documents(settings.processed_dir)
            for c in chunk_document(doc, count=count)]  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Judge-human agreement on claim verdicts.")
    sub = parser.add_subparsers(dest="command", required=True)
    ex = sub.add_parser("export", help="blind sample of claims to label by hand")
    ex.add_argument("report", type=Path)
    ex.add_argument("-n", type=int, default=20)
    ex.add_argument("--seed", type=int, default=0)
    ex.add_argument("--out-dir", type=Path, default=Path("eval/reports"))
    ex.add_argument(
        "--with-sources",
        action="store_true",
        help="add the text of the sources shown to the judge (needs the index)",
    )
    ex.add_argument(
        "--cache",
        type=Path,
        default=None,
        help="LLM cache (default: cache_path of configs/generation_eval.yaml)",
    )
    sc = sub.add_parser("score", help="agreement of a labelled sample")
    sc.add_argument("csv", type=Path)
    args = parser.parse_args(argv)
    if args.command == "export":
        texts = _pipeline_texts(args.cache) if args.with_sources else None
        csv_path, sidecar = export(args.report, args.out_dir, args.n, args.seed, texts)
        print(f"label the human_supported column (yes/no) of {csv_path}")
        print(f"(the judge's verdicts are in {sidecar}: do not open it before labelling)")
        return 0
    result = score(args.csv)
    print(json.dumps(result, indent=2))
    print("judge_lenient = judge says supported, human says not (the risky error)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
