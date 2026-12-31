"""A minimal tracer: one trace per request, nested spans, pluggable sinks (ADR 0013).

Why not the OpenTelemetry or Langfuse SDKs: a request here has three or four spans
(retrieval, one or two LLM calls), and the SDKs bring dependency trees and global state
(providers, processors) for features we do not use. This module keeps the same data model
(trace id, span id, parent, start/end, attributes, status), so `otlp.LangfuseOtlpSink`
can ship it to any OTLP/HTTP backend.

- `Tracer.trace(name)` opens the root span of a request; `Tracer.span(name, kind)` opens a
  child of the innermost open span (tracked with a context variable). When the root
  closes, the totals of its generation spans (tokens, cost) are added to it and the whole
  trace goes to every sink.
- Sinks run in one background thread by default: exporting never adds latency to the
  answer, and a failing sink only logs a warning. Observability must not break `/ask`.
- `TracedLLM` wraps any `LLM`: every chat is a ``generation`` span with model, tokens,
  cost and (optionally) prompt and answer.
"""

import json
import logging
import secrets
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from mifid_compass.llm import LLM, Completion, Usage, _text_of
from mifid_compass.observability.config import ObservabilityConfig

log = logging.getLogger(__name__)

# span kinds (Langfuse observation types)
TRACE, SPAN, GENERATION, RETRIEVER = "trace", "span", "generation", "retriever"

# attribute keys with a meaning for the sinks; any other key is metadata
INPUT, OUTPUT, MODEL = "input", "output", "model"
PROMPT_TOKENS, COMPLETION_TOKENS = "usage.prompt_tokens", "usage.completion_tokens"
COST = "cost.total"


@dataclass
class Span:
    name: str
    kind: str
    trace_id: str  # 32 hex chars (OTLP)
    span_id: str  # 16 hex chars
    parent_id: str | None
    start_ns: int
    end_ns: int | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def set(self, **attributes: Any) -> None:
        self.attributes.update({k: v for k, v in attributes.items() if v is not None})

    def set_attr(self, key: str, value: Any) -> None:
        """For keys that are not identifiers (``usage.prompt_tokens``)."""
        if value is not None:
            self.attributes[key] = value

    @property
    def duration_ms(self) -> float | None:
        if self.end_ns is None:
            return None
        return (self.end_ns - self.start_ns) / 1e6

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "trace_id": self.trace_id,
                "span_id": self.span_id, "parent_id": self.parent_id,
                "start_ns": self.start_ns, "end_ns": self.end_ns,
                "duration_ms": self.duration_ms, "attributes": self.attributes,
                "error": self.error}  # fmt: skip


class Sink(Protocol):
    def export(self, spans: Sequence[Span]) -> None:
        """Receives one finished trace; the root span is first."""


@dataclass
class _Active:
    spans: list[Span]
    stack: list[Span]


_ACTIVE: ContextVar[_Active | None] = ContextVar("mifid_compass_trace", default=None)


def _hex(n_bytes: int) -> str:
    return secrets.token_hex(n_bytes)


class Tracer:
    def __init__(
        self,
        sinks: Sequence[Sink] = (),
        background: bool = True,
        clock_ns: Callable[[], int] = time.time_ns,
    ) -> None:
        self.sinks = list(sinks)
        self._clock_ns = clock_ns
        self._executor = (ThreadPoolExecutor(max_workers=1, thread_name_prefix="trace-export")
                          if background and self.sinks else None)  # fmt: skip

    @property
    def enabled(self) -> bool:
        return bool(self.sinks)

    @contextmanager
    def trace(self, name: str, **attributes: Any) -> Iterator[Span]:
        """Root span of a request. Nested `trace` calls become plain spans."""
        if _ACTIVE.get() is not None:
            with self.span(name, SPAN, **attributes) as span:
                yield span
            return
        root = Span(name, TRACE, _hex(16), _hex(8), None, self._clock_ns())
        root.set(**attributes)
        active = _Active([root], [root])
        token = _ACTIVE.set(active)
        try:
            yield root
        except BaseException as e:
            root.error = f"{type(e).__name__}: {e}"
            raise
        finally:
            root.end_ns = self._clock_ns()
            _ACTIVE.reset(token)
            _add_totals(root, active.spans)
            self._export(active.spans)

    @contextmanager
    def span(self, name: str, kind: str = SPAN, **attributes: Any) -> Iterator[Span]:
        """Child of the innermost open span; outside a trace it is recorded nowhere."""
        active = _ACTIVE.get()
        parent = active.stack[-1] if active else None
        span = Span(name, kind, parent.trace_id if parent else _hex(16), _hex(8),
                    parent.span_id if parent else None, self._clock_ns())  # fmt: skip
        span.set(**attributes)
        if active:
            active.spans.append(span)
            active.stack.append(span)
        try:
            yield span
        except BaseException as e:
            span.error = f"{type(e).__name__}: {e}"
            raise
        finally:
            span.end_ns = self._clock_ns()
            if active:
                active.stack.pop()

    def _export(self, spans: Sequence[Span]) -> None:
        for sink in self.sinks:
            if self._executor is not None:
                self._executor.submit(_safe_export, sink, list(spans))
            else:
                _safe_export(sink, spans)

    def close(self) -> None:
        """Waits for pending exports (call on shutdown)."""
        if self._executor is not None:
            self._executor.shutdown(wait=True)


def _safe_export(sink: Sink, spans: Sequence[Span]) -> None:
    try:
        sink.export(spans)
    except Exception as e:  # observability never breaks the request
        log.warning("trace export to %s failed: %s", type(sink).__name__, e)


def _add_totals(root: Span, spans: Sequence[Span]) -> None:
    generations = [s for s in spans if s.kind == GENERATION]
    if not generations:
        return
    root.set_attr("llm_calls", len(generations))
    for key in (PROMPT_TOKENS, COMPLETION_TOKENS):
        values = [s.attributes[key] for s in generations if key in s.attributes]
        if values:
            root.set_attr(key, sum(values))
    costs = [s.attributes[COST] for s in generations if COST in s.attributes]
    if costs:
        root.set_attr(COST, sum(costs))


class JsonlSink:
    """One JSON line per trace: the root span with its children under ``spans``."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def export(self, spans: Sequence[Span]) -> None:
        root, *children = spans
        row = root.to_dict() | {"spans": [s.to_dict() for s in children]}
        line = json.dumps(row, ensure_ascii=False, default=str)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")


class MemorySink:
    """Keeps the traces in memory (tests)."""

    def __init__(self) -> None:
        self.traces: list[list[Span]] = []

    def export(self, spans: Sequence[Span]) -> None:
        self.traces.append(list(spans))


class TracedLLM:
    """An `LLM` whose calls are ``generation`` spans with tokens and cost."""

    def __init__(self, llm: LLM, tracer: Tracer, cfg: ObservabilityConfig) -> None:
        self.llm = llm
        self.name = llm.name
        self.tracer = tracer
        self.cfg = cfg

    def chat(self, prompt: str, system: str | None = None, json_mode: bool = False) -> Completion:
        with self.tracer.span("llm.chat", GENERATION, model=self.name,
                              json_mode=json_mode) as span:  # fmt: skip
            if self.cfg.capture_content:
                full = prompt if system is None else f"[system]\n{system}\n\n[user]\n{prompt}"
                span.set(input=self.cfg.clip(full))
            completion = self.llm.chat(prompt, system=system, json_mode=json_mode)
            span.set(finish_reason=completion.finish_reason)
            record_usage(span, self.cfg, self.name, completion.usage)
            if self.cfg.capture_content:
                span.set(output=self.cfg.clip(completion.text))
            return completion

    def complete(self, prompt: str, system: str | None = None) -> str:
        return _text_of(self.name, self.chat(prompt, system))


def record_usage(span: Span, cfg: ObservabilityConfig, llm_name: str, usage: Usage | None) -> None:
    if usage is None:
        span.set(usage_reported=False)
        return
    span.set_attr(PROMPT_TOKENS, usage.prompt_tokens)
    span.set_attr(COMPLETION_TOKENS, usage.completion_tokens)
    cost = cfg.cost(llm_name, usage)
    if cost is not None:
        span.set_attr(COST, cost)
        span.set_attr("cost.currency", cfg.currency)
