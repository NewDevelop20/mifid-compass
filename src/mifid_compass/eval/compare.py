"""Paired comparison of two retrieval or generation reports on the same items (ADR 0006).

    uv run python -m mifid_compass.eval.compare eval/reports/A.json eval/reports/B.json
        [--metrics mrr recall@10] [--strict]

B is the candidate, A the reference. For every metric it prints the means, the mean
difference B - A with its paired-bootstrap interval, the paired permutation p-value,
and in how many items B improves, worsens or ties. The verdict applies the acceptance
rule of ADR 0006: a significant gain in MRR or R@10 and no significant loss in the other.

Both reports must cover the same items; with --strict a mismatch is an error, otherwise
the comparison runs on the common items and says how many were dropped. Generation reports
(eval.generation) are compared the same way with their metrics, e.g.
``--metrics answer_correctness faithfulness citation_precision``; each metric is paired on
the items where both reports define it (its n is printed).
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from mifid_compass.config import get_settings
from mifid_compass.eval.config import Bootstrap, load_eval_config
from mifid_compass.eval.stats import PairedResult, paired_comparison

DEFAULT_METRICS = ("mrr", "recall@10")


class MismatchError(ValueError):
    """The two reports were not run on the same items."""


def load_report(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def paired_items(
    a: dict[str, Any], b: dict[str, Any], strict: bool, items_with: str | None = None
) -> tuple[list[str], int]:
    """Ids of A also in B; with `items_with`, only items whose field is true in A."""
    ids_a = [i["id"] for i in a["items"] if items_with is None or i.get(items_with)]
    keep = set(ids_a) if items_with else None
    ids_b = {i["id"] for i in b["items"] if keep is None or i["id"] in keep}
    common = [i for i in ids_a if i in ids_b]
    dropped = len(set(ids_a) ^ ids_b)
    if not common:
        raise MismatchError("the reports have no item in common")
    if strict and dropped:
        raise MismatchError(f"{dropped} items are in only one of the reports")
    return common, dropped


def compare(
    a: dict[str, Any],
    b: dict[str, Any],
    boot: Bootstrap,
    metrics: tuple[str, ...] = DEFAULT_METRICS,
    strict: bool = False,
    items_with: str | None = None,
) -> tuple[list[PairedResult], int]:
    common, dropped = paired_items(a, b, strict, items_with)
    by_a = {i["id"]: i["metrics"] for i in a["items"]}
    by_b = {i["id"]: i["metrics"] for i in b["items"]}
    results = []
    for m in metrics:
        # generation reports: a metric can be undefined for an item (e.g. faithfulness of an
        # abstention), so each metric is paired on the items that have it in both reports
        ids = [i for i in common if m in by_a[i] and m in by_b[i]]
        if not ids:
            raise KeyError(f"metric {m!r} is in no item of both reports")
        results.append(paired_comparison([by_a[i][m] for i in ids], [by_b[i][m] for i in ids],
                                         m, boot.resamples, boot.seed,
                                         boot.confidence))  # fmt: skip
    return results, dropped


# Metrics where a lower value is better: a significant drop is a gain (generation reports).
LOWER_IS_BETTER = frozenset({"false_abstention", "non_answer", "cut_paragraphs"})
# Descriptive metrics (size of the context): printed, but neither a gain nor a loss.
NEUTRAL = frozenset({"tokens", "sources"})


def improved(r: PairedResult) -> bool:
    """B is significantly better than A on this metric, in the metric's own direction."""
    better = r.diff < 0 if r.metric in LOWER_IS_BETTER else r.diff > 0
    return r.significant and better


def _better_worse(r: PairedResult) -> str:
    """Items where B is better / worse than A, in the metric's own direction."""
    if r.metric in LOWER_IS_BETTER:
        return f"{r.worse} / {r.better}"
    return f"{r.better} / {r.worse}"


def verdict(results: list[PairedResult]) -> str:
    """ADR 0006: accept B if one metric improves significantly and none worsens significantly."""
    results = [r for r in results if r.metric not in NEUTRAL]
    gains = [r.metric for r in results if improved(r)]
    losses = [r.metric for r in results if r.significant and not improved(r)]
    if losses:
        return f"REJECT: significant loss in {', '.join(losses)}"
    if gains:
        return f"ACCEPT: significant gain in {', '.join(gains)}, no significant loss"
    return "NO DIFFERENCE: no metric changes significantly"


def render(a: dict[str, Any], b: dict[str, Any], results: list[PairedResult], dropped: int) -> str:
    conf = f"{results[0].confidence:.0%}" if results else ""
    split_a = a.get("config", {}).get("split", "all")
    split_b = b.get("config", {}).get("split", "all")
    lines = [
        f"A (reference): {a['label']} [{split_a}]",
        f"B (candidate): {b['label']} [{split_b}]",
        f"paired items: {results[0].n if results else 0}"
        + (f" ({dropped} items in only one report, dropped)" if dropped else ""),
        "",
        f"| metric | n | A | B | B - A | {conf} CI | p | better / worse / tie | significant |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(
            f"| {r.metric} | {r.n} | {r.mean_a:.3f} | {r.mean_b:.3f} | {r.diff:+.3f} | "
            f"[{r.ci[0]:+.3f}, {r.ci[1]:+.3f}] | {r.p_value:.3f} | "
            f"{_better_worse(r)} / {r.ties} | {'yes' if r.significant else 'no'} |"
        )
    lines += ["", verdict(results)]
    if split_a != split_b:
        lines.append(f"WARNING: different splits ({split_a} vs {split_b})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Paired comparison of two retrieval reports.")
    parser.add_argument("reference", type=Path, help="report A (JSON)")
    parser.add_argument("candidate", type=Path, help="report B (JSON)")
    parser.add_argument("--metrics", nargs="+", default=list(DEFAULT_METRICS))
    parser.add_argument("--strict", action="store_true", help="fail if the items differ")
    parser.add_argument("--items-with", default=None,
                        help="only items whose field is true in A (cites_provision)")  # fmt: skip
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)
    cfg = load_eval_config(args.config or get_settings().eval_config_path)
    a, b = load_report(args.reference), load_report(args.candidate)
    try:
        results, dropped = compare(a, b, cfg.bootstrap, tuple(args.metrics), args.strict,
                                   args.items_with)  # fmt: skip
    except (MismatchError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(render(a, b, results, dropped))
    return 0


if __name__ == "__main__":
    sys.exit(main())
