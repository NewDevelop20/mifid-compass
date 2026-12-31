"""Ship traces to Langfuse through its OpenTelemetry endpoint (OTLP/HTTP, JSON encoding).

Langfuse removed its legacy ingestion API on 2026-11-16; OTLP is the supported way to send
traces without its SDK (https://langfuse.com/integrations/native/opentelemetry). The
payload is built by hand from our spans (ADR 0013): IDs are hex strings, times are Unix
nanoseconds, and the attributes Langfuse reads are mapped:

- kind -> ``langfuse.observation.type`` (span, generation, retriever)
- model -> ``langfuse.observation.model.name``
- tokens -> ``langfuse.observation.usage_details`` ({"input", "output", "total"})
- cost -> ``langfuse.observation.cost_details`` ({"total"})
- input/output -> ``langfuse.observation.input`` / ``.output`` (and ``langfuse.trace.*``
  on the root)
- any other attribute -> ``langfuse.observation.metadata.<key>``
"""

import base64
import json
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from mifid_compass.config import Settings
from mifid_compass.observability.tracing import (
    COMPLETION_TOKENS,
    COST,
    INPUT,
    MODEL,
    OUTPUT,
    PROMPT_TOKENS,
    TRACE,
    Span,
)

OTLP_TRACES_PATH = "/api/public/otel/v1/traces"
SERVICE_NAME = "mifid-compass"
_STATUS_ERROR = 2
_KIND_INTERNAL = 1
_RESERVED = {INPUT, OUTPUT, MODEL, PROMPT_TOKENS, COMPLETION_TOKENS, COST, "cost.currency"}


def _value(v: Any) -> dict[str, Any]:
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}  # proto3 JSON encodes int64 as a string
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, str):
        return {"stringValue": v}
    return {"stringValue": json.dumps(v, ensure_ascii=False, default=str)}


def _attrs(mapping: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [{"key": k, "value": _value(v)} for k, v in mapping.items() if v is not None]


def langfuse_attributes(span: Span, trace_name: str) -> dict[str, Any]:
    a = span.attributes
    out: dict[str, Any] = {
        "langfuse.observation.type": "span" if span.kind == TRACE else span.kind,
        "langfuse.trace.name": trace_name,  # on every span: Langfuse filters per span
    }
    if MODEL in a:
        out["langfuse.observation.model.name"] = str(a[MODEL]).split(":", 1)[-1]
    if PROMPT_TOKENS in a or COMPLETION_TOKENS in a:
        inp, outp = int(a.get(PROMPT_TOKENS, 0)), int(a.get(COMPLETION_TOKENS, 0))
        usage = {"input": inp, "output": outp, "total": inp + outp}
        out["langfuse.observation.usage_details"] = json.dumps(usage)
    if COST in a:
        out["langfuse.observation.cost_details"] = json.dumps({"total": a[COST]})
    for key in (INPUT, OUTPUT):
        if key in a:
            out[f"langfuse.observation.{key}"] = a[key]
            if span.kind == TRACE:
                out[f"langfuse.trace.{key}"] = a[key]
    for key, value in a.items():
        if key not in _RESERVED:
            out[f"langfuse.observation.metadata.{key}"] = value
    return out


def to_otlp(spans: Sequence[Span]) -> dict[str, Any]:
    """OTLP/JSON ``ExportTraceServiceRequest`` for one trace (root span first)."""
    trace_name = spans[0].name
    otlp_spans = []
    for s in spans:
        item: dict[str, Any] = {
            "traceId": s.trace_id,
            "spanId": s.span_id,
            "name": s.name,
            "kind": _KIND_INTERNAL,
            "startTimeUnixNano": str(s.start_ns),
            "endTimeUnixNano": str(s.end_ns if s.end_ns is not None else s.start_ns),
            "attributes": _attrs(langfuse_attributes(s, trace_name)),
        }
        if s.parent_id:
            item["parentSpanId"] = s.parent_id
        if s.error:
            item["status"] = {"code": _STATUS_ERROR, "message": s.error}
        otlp_spans.append(item)
    return {"resourceSpans": [{
        "resource": {"attributes": _attrs({"service.name": SERVICE_NAME})},
        "scopeSpans": [{"scope": {"name": "mifid_compass"}, "spans": otlp_spans}],
    }]}  # fmt: skip


def langfuse_headers(
    secret_key: str, project_id: str | None = None, public_key: str | None = None
) -> dict[str, str]:
    """Bearer secret key + project id (Langfuse v4), else Basic public:secret (older)."""
    if project_id:
        return {"Authorization": f"Bearer {secret_key}", "langfuse-project-id": project_id,
                "x-langfuse-ingestion-version": "4"}  # fmt: skip
    if public_key:
        token = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
        return {"Authorization": f"Basic {token}"}
    raise ValueError("Langfuse needs MIFID_LANGFUSE_PROJECT_ID or MIFID_LANGFUSE_PUBLIC_KEY")


class LangfuseOtlpSink:
    def __init__(
        self,
        host: str,
        headers: Mapping[str, str],
        timeout_s: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.url = host.rstrip("/") + OTLP_TRACES_PATH
        # the keys live only in the client headers: never in logs or errors
        self._client = httpx.Client(headers=dict(headers), timeout=timeout_s,
                                    transport=transport)  # fmt: skip

    @classmethod
    def from_settings(cls, settings: Settings) -> "LangfuseOtlpSink | None":
        if not settings.langfuse_secret_key:
            return None
        headers = langfuse_headers(settings.langfuse_secret_key, settings.langfuse_project_id,
                                   settings.langfuse_public_key)  # fmt: skip
        return cls(settings.langfuse_host, headers)

    def export(self, spans: Sequence[Span]) -> None:
        response = self._client.post(self.url, json=to_otlp(spans))
        if response.is_error:
            raise RuntimeError(f"Langfuse OTLP endpoint answered HTTP {response.status_code}")
