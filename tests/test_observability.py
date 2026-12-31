"""Tracer, sinks, Langfuse OTLP payload, token usage and the latency report (no network)."""

import base64
import json
from pathlib import Path

import httpx
import pytest

from mifid_compass.config import Settings
from mifid_compass.llm import FakeLLM, OllamaLLM, OpenAICompatibleLLM, Usage
from mifid_compass.observability import build_tracer, load_observability_config
from mifid_compass.observability.config import ObservabilityConfig, Price
from mifid_compass.observability.otlp import (
    OTLP_TRACES_PATH,
    LangfuseOtlpSink,
    langfuse_headers,
    to_otlp,
)
from mifid_compass.observability.report import (
    format_report,
    load_traces,
    percentile,
    summarise,
)
from mifid_compass.observability.tracing import (
    COST,
    GENERATION,
    PROMPT_TOKENS,
    RETRIEVER,
    TRACE,
    JsonlSink,
    MemorySink,
    TracedLLM,
    Tracer,
)

ROOT = Path(__file__).resolve().parents[1]
CFG = ObservabilityConfig(prices={"paid-model": Price(input_per_mtok=1.0, output_per_mtok=4.0)})


class Clock:
    def __init__(self) -> None:
        self.t = 0

    def __call__(self) -> int:
        self.t += 1_000_000  # 1 ms per reading
        return self.t


def _tracer(sink: MemorySink) -> Tracer:
    return Tracer([sink], background=False, clock_ns=Clock())


# --- tracer ----------------------------------------------------------------------------------


def test_spans_nest_under_the_trace_and_are_exported_once() -> None:
    sink = MemorySink()
    tracer = _tracer(sink)
    with tracer.trace("ask", k=5) as root:
        with tracer.span("retrieval", RETRIEVER) as r:
            r.set(hits=3)
        with tracer.span("generation"), tracer.span("llm.chat", GENERATION):
            pass
    assert len(sink.traces) == 1
    spans = sink.traces[0]
    assert [s.name for s in spans] == ["ask", "retrieval", "generation", "llm.chat"]
    assert spans[0] is root and root.kind == TRACE and root.parent_id is None
    assert {s.trace_id for s in spans} == {root.trace_id} and len(root.trace_id) == 32
    assert spans[1].parent_id == root.span_id
    assert spans[3].parent_id == spans[2].span_id
    assert all(s.end_ns is not None and s.duration_ms and s.duration_ms > 0 for s in spans)
    assert spans[1].attributes == {"hits": 3}


def test_errors_are_recorded_and_reraised() -> None:
    sink = MemorySink()
    tracer = _tracer(sink)
    with pytest.raises(ValueError), tracer.trace("ask"), tracer.span("generation"):
        raise ValueError("boom")
    root, gen = sink.traces[0]
    assert gen.error == "ValueError: boom" and root.error == "ValueError: boom"


def test_spans_outside_a_trace_are_not_exported() -> None:
    sink = MemorySink()
    tracer = _tracer(sink)
    with tracer.span("loose") as s:
        pass
    assert s.duration_ms is not None and sink.traces == []


def test_a_failing_sink_never_breaks_the_request(caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        def export(self, spans: object) -> None:
            raise OSError("disk full")

    good = MemorySink()
    tracer = Tracer([Broken(), good], background=False)
    with tracer.trace("ask"):
        pass
    assert len(good.traces) == 1 and "disk full" in caplog.text


def test_background_export_finishes_on_close() -> None:
    sink = MemorySink()
    tracer = Tracer([sink])
    with tracer.trace("ask"):
        pass
    tracer.close()
    assert len(sink.traces) == 1


# --- LLM usage and cost ----------------------------------------------------------------------


def test_traced_llm_records_tokens_cost_and_content_and_totals_reach_the_root() -> None:
    sink = MemorySink()
    tracer = _tracer(sink)
    llm = FakeLLM(lambda p: "ok", usage=Usage(1000, 250))
    llm.name = "openai_compatible:paid-model"
    traced = TracedLLM(llm, tracer, CFG)
    with tracer.trace("ask"):
        traced.chat("question", system="rules")
        traced.chat("again")
    root, first, _ = sink.traces[0]
    assert first.kind == GENERATION and first.attributes["model"] == llm.name
    assert first.attributes[PROMPT_TOKENS] == 1000
    assert first.attributes[COST] == pytest.approx((1000 * 1.0 + 250 * 4.0) / 1e6)
    assert "[system]\nrules" in first.attributes["input"] and first.attributes["output"] == "ok"
    assert root.attributes["llm_calls"] == 2
    assert root.attributes[PROMPT_TOKENS] == 2000
    assert root.attributes[COST] == pytest.approx(2 * 0.002)


def test_content_capture_can_be_switched_off_and_unknown_models_have_no_cost() -> None:
    sink = MemorySink()
    tracer = _tracer(sink)
    cfg = ObservabilityConfig(capture_content=False)
    with tracer.trace("ask"):
        TracedLLM(FakeLLM(lambda p: "secret", usage=Usage(10, 5)), tracer, cfg).chat("client x")
    _, gen = sink.traces[0]
    assert "input" not in gen.attributes and "output" not in gen.attributes
    assert COST not in gen.attributes and gen.attributes[PROMPT_TOKENS] == 10


def test_missing_usage_is_flagged() -> None:
    sink = MemorySink()
    tracer = _tracer(sink)
    with tracer.trace("ask"):
        TracedLLM(FakeLLM(lambda p: "x"), tracer, CFG).chat("q")
    _, gen = sink.traces[0]
    assert gen.attributes["usage_reported"] is False and PROMPT_TOKENS not in gen.attributes


def test_price_lookup_by_model_id_and_clip() -> None:
    cfg = ObservabilityConfig(max_content_chars=5, prices={
        "gemini-2.5-flash": Price(input_per_mtok=0, output_per_mtok=0)})  # fmt: skip
    assert cfg.price_for("openai_compatible:gemini-2.5-flash") is not None
    assert cfg.cost("openai_compatible:gemini-2.5-flash", Usage(10, 10)) == 0.0
    assert cfg.cost("openai_compatible:gemini-2.5-flash", None) is None
    assert cfg.clip("abcdefgh") == "abcde [... 8 chars]"


def test_repo_observability_config_prices_the_free_models() -> None:
    cfg = load_observability_config(ROOT / "configs/observability.yaml")
    assert cfg.cost("openai_compatible:gemini-3.5-flash-lite", Usage(100, 100)) == 0.0
    # retired name: traces recorded with it are still priced
    assert cfg.cost("openai_compatible:gemini-2.5-flash", Usage(100, 100)) == 0.0
    assert cfg.cost("ollama:qwen2.5:7b-instruct", Usage(100, 100)) == 0.0


def test_openai_compatible_reports_usage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}})  # fmt: skip

    llm = OpenAICompatibleLLM("m", "https://x", "k", transport=httpx.MockTransport(handler))
    assert llm.chat("q").usage == Usage(12, 3)


def test_ollama_reports_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "message": {"content": "hi"}, "done_reason": "stop",
            "prompt_eval_count": 40, "eval_count": 7})  # fmt: skip

    monkeypatch.setattr(httpx, "post", fake_post)
    assert OllamaLLM().chat("q").usage == Usage(40, 7)


# --- sinks -----------------------------------------------------------------------------------


def _sample_trace() -> list:  # type: ignore[type-arg]
    sink = MemorySink()
    tracer = _tracer(sink)
    llm = FakeLLM(lambda p: "answer", usage=Usage(100, 20))
    llm.name = "openai_compatible:paid-model"
    with tracer.trace("ask", input="¿pregunta?", k=50) as root:
        with tracer.span("retrieval", RETRIEVER):
            pass
        TracedLLM(llm, tracer, CFG).chat("prompt")
        root.set(output="respuesta")
    return sink.traces[0]


def test_jsonl_sink_writes_one_line_per_trace(tmp_path: Path) -> None:
    path = tmp_path / "t" / "traces.jsonl"
    sink = JsonlSink(path)
    sink.export(_sample_trace())
    sink.export(_sample_trace())
    rows = load_traces(path)
    assert len(rows) == 2
    assert rows[0]["name"] == "ask" and [s["name"] for s in rows[0]["spans"]] == [
        "retrieval", "llm.chat"]  # fmt: skip


def test_otlp_payload_maps_langfuse_attributes() -> None:
    spans = _sample_trace()
    payload = to_otlp(spans)
    otlp = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    root, retrieval, gen = otlp

    def attrs(span: dict) -> dict:  # type: ignore[type-arg]
        return {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}

    assert root["traceId"] == spans[0].trace_id and "parentSpanId" not in root
    assert gen["parentSpanId"] == root["spanId"]
    assert int(root["endTimeUnixNano"]) > int(root["startTimeUnixNano"])
    r, ret, g = attrs(root), attrs(retrieval), attrs(gen)
    assert r["langfuse.observation.type"] == "span" and r["langfuse.trace.name"] == "ask"
    assert r["langfuse.trace.input"] == "¿pregunta?" and r["langfuse.trace.output"] == "respuesta"
    assert r["langfuse.observation.metadata.k"] == "50"  # int64 as a string
    assert ret["langfuse.observation.type"] == "retriever"
    assert g["langfuse.observation.type"] == "generation"
    assert g["langfuse.observation.model.name"] == "paid-model"
    assert json.loads(g["langfuse.observation.usage_details"]) == {
        "input": 100, "output": 20, "total": 120}  # fmt: skip
    assert json.loads(g["langfuse.observation.cost_details"])["total"] == pytest.approx(1.8e-4)


def test_langfuse_headers() -> None:
    h = langfuse_headers("sk-lf-1", project_id="p1")
    assert h["Authorization"] == "Bearer sk-lf-1" and h["langfuse-project-id"] == "p1"
    assert h["x-langfuse-ingestion-version"] == "4"
    basic = langfuse_headers("sk-lf-1", public_key="pk-lf-1")["Authorization"]
    assert base64.b64decode(basic.removeprefix("Basic ")) == b"pk-lf-1:sk-lf-1"
    with pytest.raises(ValueError):
        langfuse_headers("sk-lf-1")


def test_langfuse_sink_posts_otlp_json_and_raises_on_http_errors() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200 if len(seen) == 1 else 401)

    sink = LangfuseOtlpSink("https://cloud.langfuse.com/", {"Authorization": "Bearer s"},
                            transport=httpx.MockTransport(handler))  # fmt: skip
    sink.export(_sample_trace())
    assert str(seen[0].url) == "https://cloud.langfuse.com" + OTLP_TRACES_PATH
    assert seen[0].headers["Authorization"] == "Bearer s"
    assert "resourceSpans" in json.loads(seen[0].content)
    with pytest.raises(RuntimeError, match="401"):
        sink.export(_sample_trace())


def test_build_tracer_adds_langfuse_only_with_a_key(tmp_path: Path) -> None:
    cfg = ObservabilityConfig(jsonl_path=tmp_path / "t.jsonl")
    assert [type(s).__name__ for s in build_tracer(Settings(_env_file=None), cfg).sinks] == [
        "JsonlSink"]  # fmt: skip
    settings = Settings(_env_file=None, langfuse_secret_key="sk", langfuse_project_id="p")
    assert [type(s).__name__ for s in build_tracer(settings, cfg).sinks] == [
        "JsonlSink", "LangfuseOtlpSink"]  # fmt: skip
    assert not build_tracer(settings, ObservabilityConfig(enabled=False)).enabled


# --- report ----------------------------------------------------------------------------------


def test_percentile_nearest_rank() -> None:
    values = [float(v) for v in range(1, 101)]
    assert percentile(values, 50) == 50 and percentile(values, 95) == 95
    assert percentile([7.0], 95) == 7.0


def test_report_summarises_latency_tokens_and_cost(tmp_path: Path) -> None:
    path = tmp_path / "traces.jsonl"
    sink = JsonlSink(path)
    for _ in range(3):
        sink.export(_sample_trace())
    rows = [*load_traces(path), {"name": "ask", "error": "boom", "duration_ms": 1}]
    report = summarise(rows)
    assert report.traces == 4 and report.errors == 1
    assert report.latency["total"].count == 3 and "retrieval" in report.latency
    assert report.mean_prompt_tokens == 100 and report.total_cost == pytest.approx(3 * 1.8e-4)
    text = format_report(report)
    assert text.splitlines()[3].startswith("total")
