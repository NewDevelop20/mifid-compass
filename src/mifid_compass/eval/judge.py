"""LLM-as-judge for the generation benchmark (ADR 0011).

Two judge calls per answered question, both returning JSON validated with Pydantic:

- **Support** (`Judge.support`): the answer is split into atomic claims; for each claim
  the judge flags gap statements ("the sources do not settle X", which prompt answer-v2
  asks for and which are not claims about the regulation: they are not scored), and
  the judge lists the source ids cited for it in the answer and the source ids, among the
  ones shown, whose text supports it. Faithfulness, citation precision and citation recall
  are computed from it (`eval.generation_metrics`). Same definition of faithfulness as
  RAGAS (supported claims / claims), with claim extraction and verification in one call.
- **Correctness** (`Judge.correctness`): RAGAS answer correctness. Statements of the
  answer and of the reference answer are classified as TP (answer statement backed by the
  reference), FP (answer statement not in the reference) and FN (reference statement
  missing from the answer).

The judge must be a different provider from the generator (no self-grading). Prompts are
in English (the judge reads English and Spanish); bump JUDGE_PROMPT_VERSION on every change:
it is part of the cache key through the prompt text and is recorded in the reports.
"""

from collections.abc import Sequence

from pydantic import BaseModel, Field

from mifid_compass.generation.answer import AnswerParseError, parse_json_model
from mifid_compass.generation.context import Source, render_sources
from mifid_compass.generation.prompts import repair_prompt
from mifid_compass.llm import LLM, LLMTruncatedError

JUDGE_PROMPT_VERSION = "judge-v2"

SYSTEM = """You are a strict, impartial evaluator of answers about EU and Spanish \
investment-services regulation (MiFID II, MiFIR, delegated acts, ESMA guidelines and Q&As, \
Ley 6/2023, CNMV Q&As). Texts may be in English or Spanish: compare meaning, not language. \
Judge only from the texts you are given, never from your own knowledge. Return ONLY a JSON \
object, with no text before or after it."""

SUPPORT_TASK = """Evaluate whether the ANSWER is supported by the SOURCES.

1. Split the answer into atomic claims: each claim states one thing and is understandable \
on its own. Skip sentences that only restate the question or introduce the answer.
2. For each claim give:
   - "gap": true if the claim only says that the sources do not cover or do not settle \
something (e.g. "the sources do not specify X"); false for every claim about the \
regulation itself.
   - "cited": the source ids written in the answer (as [S<n>]) for the sentence that \
contains the claim; [] if none.
   - "supported_by": the ids of the SOURCES below whose text supports the claim (the claim \
follows from the text; paraphrase and translation are fine; general knowledge is not). [] \
if no source supports it.

Return: {"claims": [{"claim": "...", "gap": false, "cited": ["S1"], "supported_by": ["S1", \
"S3"]}]}"""

CORRECTNESS_TASK = """Compare the ANSWER with the REFERENCE answer to the QUESTION.

Extract the factual statements of each text and classify them:
- "TP": statements of the answer that are backed by the reference;
- "FP": statements of the answer that are not in the reference (or contradict it);
- "FN": statements of the reference that are relevant to the question and missing from the \
answer.
Each statement goes in exactly one list. Write short statements, in English.

Return: {"TP": ["..."], "FP": ["..."], "FN": ["..."]}"""


class ClaimVerdict(BaseModel):
    claim: str
    gap: bool = False  # "the sources do not settle X": not a factual claim, not scored
    cited: list[str] = Field(default_factory=list)
    supported_by: list[str] = Field(default_factory=list)


class SupportJudgement(BaseModel):
    claims: list[ClaimVerdict] = Field(default_factory=list)

    def normalised(self, shown: Sequence[str]) -> "SupportJudgement":
        """Ids stripped of brackets; `supported_by` restricted to the sources shown."""
        allowed = set(shown)
        return SupportJudgement(claims=[
            ClaimVerdict(
                claim=c.claim,
                gap=c.gap,
                cited=list(dict.fromkeys(_clean(i) for i in c.cited)),
                supported_by=[i for i in dict.fromkeys(_clean(i) for i in c.supported_by)
                              if i in allowed],
            )
            for c in self.claims
        ])  # fmt: skip


class CorrectnessJudgement(BaseModel):
    tp: list[str] = Field(default_factory=list, alias="TP")
    fp: list[str] = Field(default_factory=list, alias="FP")
    fn: list[str] = Field(default_factory=list, alias="FN")

    model_config = {"populate_by_name": True}


def _clean(source_id: str) -> str:
    return source_id.strip().strip("[]").strip()


def support_prompt(question: str, answer: str, sources: Sequence[Source]) -> str:
    return (f"{SUPPORT_TASK}\n\nQUESTION:\n{question}\n\nANSWER:\n{answer}\n\n"
            f"SOURCES:\n\n{render_sources(sources)}")  # fmt: skip


def correctness_prompt(question: str, answer: str, reference: str) -> str:
    return (f"{CORRECTNESS_TASK}\n\nQUESTION:\n{question}\n\nANSWER:\n{answer}\n\n"
            f"REFERENCE:\n{reference}")  # fmt: skip


class Judge:
    def __init__(self, llm: LLM, repair_attempts: int = 1) -> None:
        self.llm = llm
        self.repair_attempts = repair_attempts

    @property
    def name(self) -> str:
        return self.llm.name

    def _ask[M: BaseModel](self, prompt: str, model: type[M]) -> M:
        current = prompt
        for attempt in range(self.repair_attempts + 1):
            completion = self.llm.chat(current, system=SYSTEM, json_mode=True)
            if completion.truncated:
                raise LLMTruncatedError(
                    f"judge {self.llm.name} truncated (finish_reason='length'): raise "
                    "MIFID_JUDGE_MAX_TOKENS"
                )
            try:
                return parse_json_model(completion.text, model)
            except AnswerParseError as e:
                if attempt == self.repair_attempts:
                    raise AnswerParseError(f"judge {self.llm.name}: invalid JSON: {e}") from e
                current = f"{prompt}\n\n{repair_prompt(completion.text, str(e))}"
        raise AssertionError("unreachable")  # pragma: no cover

    def support(self, question: str, answer: str, sources: Sequence[Source]) -> SupportJudgement:
        raw = self._ask(support_prompt(question, answer, sources), SupportJudgement)
        return raw.normalised([s.id for s in sources])

    def correctness(self, question: str, answer: str, reference: str) -> CorrectnessJudgement:
        return self._ask(correctness_prompt(question, answer, reference), CorrectnessJudgement)
