"""Cited answers: retrieval output -> prompt -> validated JSON -> resolved citations.

The LLM cites source ids (``[S3]``), never free-text references: ids are mapped to the
canonical citation of the unit, so a citation can be wrong but never invented. Rules
(ADR 0010):

- **Abstention.** No sources: abstain without calling the LLM. The LLM abstains when the
  context is not enough. "Cite or abstain": an answer with no valid citation is replaced by
  the abstention message.
- **Scope filter** (ADR 0014, `scope_config`). An answer that cites only out-of-scope
  provisions is replaced by a message naming their topic.
- **Invalid ids** (not in the context) are dropped from the answer and the citation list
  and reported in `invalid_citations`.
- **Confidence** is the LLM's own label, capped at ``medium`` when an id was invalid, the
  answer has no inline markers, or it rests only on Q&As; abstentions are ``low``.
- **Truncation.** ``finish_reason == "length"`` raises `LLMTruncatedError`: a cut JSON
  cannot be validated. An unparseable reply gets `repair_attempts` extra turns.
"""

import re
from collections.abc import Callable, Mapping, Sequence

from pydantic import BaseModel, ValidationError

from mifid_compass.generation.config import GenerationConfig
from mifid_compass.generation.context import Source, build_sources
from mifid_compass.generation.prompts import (
    STATEMENT_PROMPTS,
    repair_prompt,
    system_prompt,
    user_prompt,
)
from mifid_compass.generation.schema import (
    Citation,
    Confidence,
    GeneratedAnswer,
    LLMAnswer,
    LLMCitation,
    LLMStatements,
)
from mifid_compass.generation.scope import ScopeFilter
from mifid_compass.llm import LLM, LLMTruncatedError
from mifid_compass.retrieval.hybrid import Hit

Retriever = Callable[[str, int], Sequence[Hit]]

_MARKER = re.compile(r"\[(S\d+)\]")
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_QA_LAYER = "level_3_qa"


class AnswerParseError(ValueError):
    """The LLM reply is not the requested JSON object, even after the repair turns."""


def parse_json_model[M: BaseModel](text: str, model: type[M]) -> M:
    """The JSON object in `text`, validated as `model` (code fences and text around it are
    tolerated). Raises `AnswerParseError`."""
    body = _FENCE.sub("", text.strip())
    start, end = body.find("{"), body.rfind("}")
    if start == -1 or end < start:
        raise AnswerParseError("no JSON object in the reply")
    try:
        return model.model_validate_json(body[start : end + 1])
    except ValidationError as e:
        raise AnswerParseError(str(e)) from e


def parse_llm_answer(text: str) -> LLMAnswer:
    """The answer JSON object in `text` (code fences and text around it are tolerated)."""
    return parse_json_model(text, LLMAnswer)


def parse_statements(text: str) -> LLMAnswer:
    """The `LLMStatements` object in `text`, with the markers written after each statement."""
    raw = parse_json_model(text, LLMStatements)
    parts: list[str] = []
    ids: list[str] = []
    for s in raw.statements:
        own = list(dict.fromkeys(i.strip().strip("[]") for i in s.sources))
        body = re.sub(rf"\s*{_MARKER.pattern}", "", s.text).strip()  # the ids belong in `sources`
        parts.append(" ".join([body, "".join(f"[{i}]" for i in own)]).strip())
        ids += own
    return LLMAnswer(answer=" ".join(parts), confidence=raw.confidence, abstained=raw.abstained,
                     citations=[LLMCitation(source=i) for i in dict.fromkeys(ids)])  # fmt: skip


def cited_ids(raw: LLMAnswer) -> list[str]:
    """Ids cited in the citation list and inline, in order of first appearance."""
    ids = [c.source.strip().strip("[]") for c in raw.citations]
    ids += _MARKER.findall(raw.answer)
    return list(dict.fromkeys(ids))


def _citation(src: Source, quote: str) -> Citation:
    return Citation(source_id=src.id, doc_id=src.doc_id, unit_id=src.unit_id,
                    citation=src.citation, title=src.title, layer=src.layer,
                    language=src.language, quote=quote)  # fmt: skip


class AnswerGenerator:
    def __init__(
        self,
        llm: LLM,
        cfg: GenerationConfig | None = None,
        retriever: Retriever | None = None,
        titles: Mapping[str, str] | None = None,
    ) -> None:
        self.llm = llm
        self.cfg = cfg or GenerationConfig()
        self.retriever = retriever
        self.titles = titles or {}
        self.scope = ScopeFilter.from_file(self.cfg.scope_config) if self.cfg.scope_config else None
        self.last_sources: list[Source] = []

    def answer(self, question: str) -> GeneratedAnswer:
        if self.retriever is None:
            raise ValueError("AnswerGenerator.answer needs a retriever")
        return self.answer_from_hits(question, self.retriever(question, self.cfg.k))

    def answer_from_hits(self, question: str, hits: Sequence[Hit]) -> GeneratedAnswer:
        sources = build_sources(hits, self.cfg.context, self.titles)
        self.last_sources = sources
        if not sources:
            return self._abstain(question, "no_context", sources)
        warnings: list[str] = []
        raw = self._ask(question, sources, warnings)
        return self._resolve(question, raw, sources, warnings)

    # --- internals ---------------------------------------------------------------------------

    def _ask(self, question: str, sources: Sequence[Source], warnings: list[str]) -> LLMAnswer:
        base = user_prompt(question, sources)
        prompt = base
        parse = (
            parse_statements if self.cfg.prompt_version in STATEMENT_PROMPTS else parse_llm_answer
        )
        for attempt in range(self.cfg.repair_attempts + 1):
            completion = self.llm.chat(
                prompt, system=system_prompt(self.cfg.prompt_version), json_mode=self.cfg.json_mode
            )
            if completion.truncated:
                raise LLMTruncatedError(
                    f"{self.llm.name} answer truncated (finish_reason='length'): the JSON "
                    "cannot be validated; raise MIFID_LLM_MAX_TOKENS or lower "
                    "context.max_tokens in configs/generation.yaml"
                )
            try:
                raw = parse(completion.text)
            except AnswerParseError as e:
                if attempt == self.cfg.repair_attempts:
                    raise AnswerParseError(
                        f"{self.llm.name} did not return valid JSON after {attempt + 1} "
                        f"attempt(s): {e}"
                    ) from e
                prompt = f"{base}\n\n{repair_prompt(completion.text, str(e))}"
                continue
            if attempt:
                warnings.append(f"json_repaired_after_{attempt}_retries")
            return raw
        raise AssertionError("unreachable")  # pragma: no cover

    def _resolve(
        self, question: str, raw: LLMAnswer, sources: Sequence[Source], warnings: list[str]
    ) -> GeneratedAnswer:
        by_id = {s.id: s for s in sources}
        quotes = {c.source.strip().strip("[]"): c.quote for c in raw.citations}
        ids = cited_ids(raw)
        invalid = [i for i in ids if i not in by_id]
        citations = [_citation(by_id[i], quotes.get(i, "")) for i in ids if i in by_id]
        text = _MARKER.sub(lambda m: m.group(0) if m.group(1) in by_id else "", raw.answer)
        if invalid:
            warnings.append(f"invalid_citations_dropped: {', '.join(invalid)}")

        if raw.abstained:
            return self._abstain(question, "llm", sources, text.strip() or None, citations,
                                 invalid, warnings)  # fmt: skip
        if not citations:
            warnings.append("answer_without_valid_citations_discarded")
            return self._abstain(question, "no_valid_citations", sources, None, [], invalid,
                                 warnings)  # fmt: skip

        if self.scope and (topics := self.scope.rejects((c.doc_id, c.unit_id) for c in citations)):
            warnings.append(f"scope_filter: {', '.join(t.id for t in topics)}")
            return self._abstain(question, "out_of_scope", sources, self.scope.message(topics),
                                 [], invalid, warnings)  # fmt: skip

        confidence = raw.confidence
        if invalid:
            confidence = confidence.cap(Confidence.MEDIUM)
        if not _MARKER.search(text):
            warnings.append("no_inline_citation_markers")
            confidence = confidence.cap(Confidence.MEDIUM)
        if all(c.layer == _QA_LAYER for c in citations):
            confidence = confidence.cap(Confidence.MEDIUM)
        return GeneratedAnswer(question=question, answer=text.strip(), citations=citations,
                               confidence=confidence, invalid_citations=invalid,
                               warnings=warnings, prompt_version=self.cfg.prompt_version,
                               model=self.llm.name, source_count=len(sources))  # fmt: skip

    def _abstain(
        self,
        question: str,
        reason: str,
        sources: Sequence[Source],
        text: str | None = None,
        citations: Sequence[Citation] = (),
        invalid: Sequence[str] = (),
        warnings: Sequence[str] = (),
    ) -> GeneratedAnswer:
        return GeneratedAnswer(question=question, answer=text or self.cfg.abstention_message,
                               citations=list(citations), confidence=Confidence.LOW,
                               abstained=True, abstention_reason=reason,
                               invalid_citations=list(invalid), warnings=list(warnings),
                               prompt_version=self.cfg.prompt_version, model=self.llm.name,
                               source_count=len(sources))  # fmt: skip
