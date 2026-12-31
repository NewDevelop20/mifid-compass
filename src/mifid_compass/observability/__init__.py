"""Tracing of requests: latency per stage, tokens and cost per query (Phase 7, ADR 0013)."""

from mifid_compass.config import Settings
from mifid_compass.observability.config import ObservabilityConfig, load_observability_config
from mifid_compass.observability.tracing import JsonlSink, Sink, TracedLLM, Tracer

__all__ = ["ObservabilityConfig", "TracedLLM", "Tracer", "build_tracer",
           "load_observability_config"]  # fmt: skip


def build_tracer(settings: Settings, cfg: ObservabilityConfig) -> Tracer:
    """Tracer with the local JSONL sink and, when its key is set, Langfuse."""
    from mifid_compass.observability.otlp import LangfuseOtlpSink

    if not cfg.enabled:
        return Tracer()
    sinks: list[Sink] = []
    if cfg.jsonl_path is not None:
        sinks.append(JsonlSink(cfg.jsonl_path))
    langfuse = LangfuseOtlpSink.from_settings(settings)
    if langfuse is not None:
        sinks.append(langfuse)
    return Tracer(sinks)
