"""The question-answering service behind the API: retrieval + cited answer, traced.

Heavy objects (bge-m3, the reranker, the Qdrant client) are built once by `build_service`
and shared by every request. Requests are serialised with a lock: embedded Qdrant allows a
single client, the models are CPU-bound (concurrent requests would only slow each other
down) and `AnswerGenerator.last_sources` is per-call state. ADR 0012.
"""

import threading
from collections.abc import Callable, Sequence
from typing import Any

from mifid_compass.api.schemas import AskRequest, AskResponse, SourceText, Timings, UsageOut
from mifid_compass.config import Settings
from mifid_compass.generation.answer import AnswerGenerator, Retriever
from mifid_compass.generation.schema import GeneratedAnswer
from mifid_compass.observability import ObservabilityConfig, Tracer
from mifid_compass.observability.tracing import (
    COMPLETION_TOKENS,
    COST,
    PROMPT_TOKENS,
    RETRIEVER,
    Span,
)


class AskService:
    def __init__(
        self,
        generator: AnswerGenerator,
        retriever: Retriever,
        tracer: Tracer,
        obs_cfg: ObservabilityConfig,
        collection: str | None = None,
        closers: Sequence[Callable[[], Any]] = (),
    ) -> None:
        self.generator = generator
        self.retriever = retriever
        self.tracer = tracer
        self.obs_cfg = obs_cfg
        self.collection = collection
        self._closers = list(closers)
        self._lock = threading.Lock()

    @property
    def model(self) -> str:
        return self.generator.llm.name

    @property
    def prompt_version(self) -> str:
        return self.generator.cfg.prompt_version

    def ask(self, request: AskRequest) -> AskResponse:
        question = request.question.strip()
        k = request.k or self.generator.cfg.k
        content = self.obs_cfg.capture_content
        with self._lock, self.tracer.trace(
            "ask", input=question if content else None, k=k, model=self.model,
            prompt_version=self.prompt_version,
        ) as root:  # fmt: skip
            with self.tracer.span("retrieval", RETRIEVER, k=k) as retrieval:
                hits = self.retriever(question, k)
                units = {(h.chunk.doc_id, h.chunk.unit_id) for h in hits}
                retrieval.set(hits=len(hits), units=len(units))
            with self.tracer.span("generation") as generation:
                result = self.generator.answer_from_hits(question, hits)
                generation.set(sources=result.source_count, citations=len(result.citations),
                               abstained=result.abstained,
                               abstention_reason=result.abstention_reason,
                               confidence=result.confidence.value)  # fmt: skip
            root.set(output=result.answer if content else None, abstained=result.abstained,
                     confidence=result.confidence.value)  # fmt: skip
            sources = self._cited_sources(result)
        return AskResponse(result=result, sources=sources,
                           timings=_timings(root, retrieval, generation),
                           usage=self._usage(root), trace_id=root.trace_id)  # fmt: skip

    def _cited_sources(self, result: GeneratedAnswer) -> list[SourceText]:
        cited = {c.source_id for c in result.citations}
        return [SourceText(source_id=s.id, title=s.title, citation=s.citation, layer=s.layer,
                           language=s.language, text=s.text)
                for s in self.generator.last_sources if s.id in cited]  # fmt: skip

    def _usage(self, root: Span) -> UsageOut:
        a = root.attributes
        return UsageOut(prompt_tokens=a.get(PROMPT_TOKENS),
                        completion_tokens=a.get(COMPLETION_TOKENS), cost=a.get(COST),
                        currency=self.obs_cfg.currency)  # fmt: skip

    def close(self) -> None:
        for close in self._closers:
            close()


def _timings(root: Span, retrieval: Span, generation: Span) -> Timings:
    return Timings(total_ms=root.duration_ms or 0.0, retrieval_ms=retrieval.duration_ms or 0.0,
                   generation_ms=generation.duration_ms or 0.0)  # fmt: skip


def build_service(settings: Settings) -> AskService:
    """The service over the configured index, LLM and configs (loads the models)."""
    from mifid_compass.generation.config import load_generation_config
    from mifid_compass.generation.pipeline import build_pipeline
    from mifid_compass.llm import get_llm
    from mifid_compass.observability import TracedLLM, build_tracer, load_observability_config
    from mifid_compass.retrieval.layered import load_retrieval_config

    obs_cfg = load_observability_config(settings.observability_config_path)
    tracer = build_tracer(settings, obs_cfg)
    gcfg = load_generation_config(settings.generation_config_path)
    rcfg = load_retrieval_config(settings.retrieval_config_path)
    llm = TracedLLM(get_llm(settings), tracer, obs_cfg)  # query translation is traced too
    pipeline = build_pipeline(settings, rcfg, llm)
    generator = AnswerGenerator(llm, gcfg, pipeline.retriever, pipeline.titles)
    return AskService(generator, pipeline.retriever, tracer, obs_cfg, pipeline.collection,
                      closers=[pipeline.close, tracer.close])  # fmt: skip
