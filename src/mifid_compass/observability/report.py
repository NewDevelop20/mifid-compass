"""Operational metrics from the local traces: latency percentiles, tokens and cost per query.

Usage:
    uv run python -m mifid_compass.observability.report [data/traces/traces.jsonl] [--name ask]

Reads the JSONL written by `JsonlSink` (one line per request) and prints p50/p95 of the
total latency and of each stage (retrieval, generation), tokens and cost per query. These
are the "operational metrics" of the README evaluation section.
"""

import argparse
import json
import math
import sys
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from mifid_compass.observability.tracing import COMPLETION_TOKENS, COST, PROMPT_TOKENS


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile (q in 0..100); simple and exact on small samples."""
    if not values:
        return math.nan
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[rank - 1]


class StageStats(BaseModel):
    count: int
    p50_ms: float
    p95_ms: float
    max_ms: float


class TraceReport(BaseModel):
    traces: int
    errors: int
    latency: dict[str, StageStats]  # "total" and one entry per span name
    mean_prompt_tokens: float | None
    mean_completion_tokens: float | None
    mean_cost: float | None
    total_cost: float | None


def load_traces(path: Path, name: str | None = None) -> list[dict[str, Any]]:
    rows = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                if name is None or row.get("name") == name:
                    rows.append(row)
    return rows


def _stats(values: Sequence[float]) -> StageStats:
    return StageStats(count=len(values), p50_ms=percentile(values, 50),
                      p95_ms=percentile(values, 95), max_ms=max(values))  # fmt: skip


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarise(traces: Iterable[dict[str, Any]]) -> TraceReport:
    traces = list(traces)
    ok = [t for t in traces if not t.get("error")]
    stages: dict[str, list[float]] = defaultdict(list)
    for t in ok:
        stages["total"].append(t["duration_ms"])
        for s in t.get("spans", []):
            if s.get("duration_ms") is not None:
                stages[s["name"]].append(s["duration_ms"])

    def attr(key: str) -> list[float]:
        return [t["attributes"][key] for t in ok if key in t.get("attributes", {})]

    costs = attr(COST)
    return TraceReport(
        traces=len(traces), errors=len(traces) - len(ok),
        latency={k: _stats(v) for k, v in stages.items()},
        mean_prompt_tokens=_mean(attr(PROMPT_TOKENS)),
        mean_completion_tokens=_mean(attr(COMPLETION_TOKENS)),
        mean_cost=_mean(costs), total_cost=sum(costs) if costs else None,
    )  # fmt: skip


def format_report(r: TraceReport) -> str:
    lines = [f"traces: {r.traces} (errors: {r.errors})", "",
             f"{'stage':<20}{'n':>6}{'p50 ms':>10}{'p95 ms':>10}{'max ms':>10}"]  # fmt: skip
    for name, s in sorted(r.latency.items(), key=lambda kv: kv[0] != "total"):
        lines.append(f"{name:<20}{s.count:>6}{s.p50_ms:>10.0f}{s.p95_ms:>10.0f}{s.max_ms:>10.0f}")
    lines.append("")

    def fmt(v: float | None, spec: str) -> str:
        return "n/a" if v is None else format(v, spec)

    lines.append(f"tokens per query: prompt {fmt(r.mean_prompt_tokens, '.0f')}, "
                 f"completion {fmt(r.mean_completion_tokens, '.0f')}")  # fmt: skip
    lines.append(f"cost per query: {fmt(r.mean_cost, '.6f')} (total {fmt(r.total_cost, '.4f')})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Latency, tokens and cost from local traces.")
    parser.add_argument("path", type=Path, nargs="?", default=Path("data/traces/traces.jsonl"))
    parser.add_argument("--name", default="ask", help="trace name to keep (default: ask)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not args.path.exists():
        print(f"no traces at {args.path}", file=sys.stderr)
        return 1
    report = summarise(load_traces(args.path, args.name))
    print(report.model_dump_json(indent=2) if args.json else format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
