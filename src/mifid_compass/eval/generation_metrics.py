"""Generation metrics (ADR 0011): pure functions over judge verdicts and answers.

Judge-based (see `eval.judge`):

- ``faithfulness``: claims supported by at least one source shown to the judge / claims
  (RAGAS definition). With ``faithfulness_context: cited`` only the cited sources are
  shown, which is stricter than RAGAS (it checks against the whole retrieved context).
- ``citation_precision``: (claim, cited id) pairs where the cited source supports the
  claim / all (claim, cited id) pairs. An unnecessary or wrong citation lowers it.
- ``citation_recall``: claims supported by at least one of their own citations / claims
  (ALCE). An uncited claim, or one whose citations do not back it, lowers it.
- ``answer_correctness``: RAGAS. F1 = TP / (TP + (FP + FN) / 2) over statements,
  combined with the semantic similarity of answer and reference:
  ``w * F1 + (1 - w) * similarity`` (w = 0.75); F1 alone when no embedder is used.

Deterministic (no LLM):

- ``label_citation_precision``: cited units that are golden labels / cited units, at act
  level (MiFID II EN and ES are the same unit). A lower bound: labels are incomplete.
- ``label_cited``: 1 if any cited unit is a golden label.
- ``context_recall``: golden units among the sources shown to the generator / golden units.
- context mix: share of Spanish sources and of each layer among the sources.
"""

import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence

from mifid_compass.eval.judge import CorrectnessJudgement, SupportJudgement

UnitKey = tuple[str, str]  # (act, unit_id)

_MARKER = re.compile(r"\s*\[S\d+\]")


def strip_markers(text: str) -> str:
    return _MARKER.sub("", text).strip()


def support_metrics(judgement: SupportJudgement) -> dict[str, float]:
    """Gap statements ("the sources do not settle X") are excluded: they say nothing about
    the regulation, so they can be neither supported nor unsupported (judge-v2)."""
    gaps = sum(1 for c in judgement.claims if c.gap)
    claims = [c for c in judgement.claims if not c.gap]
    if not claims:
        return {"claims": 0.0, "gap_claims": float(gaps)}
    supported = sum(1 for c in claims if c.supported_by)
    pairs = [(c, i) for c in claims for i in c.cited]
    good_pairs = sum(1 for c, i in pairs if i in c.supported_by)
    backed = sum(1 for c in claims if set(c.cited) & set(c.supported_by))
    out = {
        "claims": float(len(claims)),
        "gap_claims": float(gaps),
        "faithfulness": supported / len(claims),
        "citation_recall": backed / len(claims),
    }
    if pairs:
        out["citation_precision"] = good_pairs / len(pairs)
    return out


def correctness_f1(j: CorrectnessJudgement) -> dict[str, float]:
    tp, fp, fn = len(j.tp), len(j.fp), len(j.fn)
    denom = tp + 0.5 * (fp + fn)
    out = {"correctness_f1": tp / denom if denom else 0.0}
    if tp + fp:
        out["statement_precision"] = tp / (tp + fp)
    if tp + fn:
        out["statement_recall"] = tp / (tp + fn)
    return out


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def answer_correctness(f1: float, similarity: float | None, f1_weight: float) -> float:
    if similarity is None:
        return f1
    return f1_weight * f1 + (1 - f1_weight) * similarity


def label_metrics(cited: Iterable[UnitKey], relevant: set[UnitKey]) -> dict[str, float]:
    units = list(dict.fromkeys(cited))
    if not units or not relevant:
        return {}
    hits = sum(1 for u in units if u in relevant)
    return {"label_citation_precision": hits / len(units), "label_cited": float(hits > 0)}


def context_metrics(
    sources: Sequence[UnitKey], languages: Sequence[str], layers: Sequence[str],
    relevant: set[UnitKey], layer_names: Iterable[str],
) -> dict[str, float]:  # fmt: skip
    out: dict[str, float] = {"sources": float(len(sources))}
    if relevant:
        out["context_recall"] = len(relevant & set(sources)) / len(relevant)
    if sources:
        out["context_share_es"] = sum(1 for lang in languages if lang == "es") / len(sources)
        for name in layer_names:
            out[f"context_share_{name}"] = sum(1 for la in layers if la == name) / len(sources)
    return out


# --- calibration -------------------------------------------------------------------------------


def calibration(
    rows: Sequence[Mapping[str, object]], threshold: float
) -> dict[str, dict[str, float]]:
    """Per confidence label: answered items, mean correctness and share >= threshold.

    `rows` hold ``confidence`` (str) and ``answer_correctness`` (float) of answered items.
    """
    out: dict[str, dict[str, float]] = {}
    for label in ("high", "medium", "low"):
        values = [float(str(r["answer_correctness"])) for r in rows if r["confidence"] == label]
        if values:
            out[label] = {
                "n": float(len(values)),
                "mean_correctness": round(sum(values) / len(values), 4),
                "share_correct": round(sum(v >= threshold for v in values) / len(values), 4),
            }
    return out


def mean_by_metric(
    per_item: Sequence[Mapping[str, float]], ci: Callable[[Sequence[float]], tuple[float, float]]
) -> dict[str, dict[str, float]]:
    """Mean, n and interval of every metric over the items that have it."""
    keys = list(dict.fromkeys(k for m in per_item for k in m))
    out: dict[str, dict[str, float]] = {}
    for k in keys:
        values = [m[k] for m in per_item if k in m]
        lo, hi = ci(values)
        out[k] = {"mean": round(sum(values) / len(values), 4), "n": float(len(values)),
                  "ci_low": round(lo, 4), "ci_high": round(hi, 4)}  # fmt: skip
    return out
