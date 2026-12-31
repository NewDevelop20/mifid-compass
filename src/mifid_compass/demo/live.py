"""The live demo without its web framework: settings, service and rendering (ADR 0019).

`demo/live/app.py` adds the Gradio page and the GPU. Everything that decides what a visitor
sees is here, so it can be tested without either.

Nothing the visitor writes is stored: the service has no trace sink, and failures are logged
by type only.
"""

import html
import logging
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from mifid_compass.api.client import status_line
from mifid_compass.api.schemas import AskRequest, AskResponse
from mifid_compass.api.service import AskService
from mifid_compass.config import Settings
from mifid_compass.demo.config import DemoConfig
from mifid_compass.demo.publish import DemoCitation, PublishError, public_citation
from mifid_compass.generation.answer import AnswerGenerator, AnswerParseError
from mifid_compass.ingest.manifest import Manifest
from mifid_compass.llm import LLM, LLMEmptyResponseError, LLMTruncatedError
from mifid_compass.observability import ObservabilityConfig, Tracer

log = logging.getLogger(__name__)

LIVE_CONFIG_PATH = Path("configs/live.yaml")
MIN_QUESTION_CHARS = 3

TOO_SHORT = "Escribe una pregunta de al menos 3 caracteres."
TOO_LONG = "La pregunta es demasiado larga: el máximo son {limit} caracteres."
CUT = (
    "El modelo no ha terminado la respuesta: se ha alargado demasiado y se ha cortado. "
    "Prueba a hacer una pregunta más concreta."
)
UNREADABLE = "El modelo ha dado una respuesta con un formato incorrecto. Prueba a reformularla."

_MARKER = re.compile(r"\[(S\d+)\]")
_BOLD = re.compile(r"\*\*(.+?)\*\*")


class LiveConfig(BaseModel):
    model: str
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")  # a commit, never a branch
    gpu_seconds: int = Field(gt=0, le=120)
    max_new_tokens: int = Field(gt=0)
    max_question_chars: int = Field(gt=0, le=1000)  # AskRequest accepts up to 1000
    examples: list[str] = Field(default_factory=list)  # question ids of configs/demo.yaml

    def example_questions(self, demo: DemoConfig) -> list[str]:
        by_id = {q.id: q.question for q in demo.questions}
        return [by_id[i] for i in self.examples]


def load_live_config(path: Path = LIVE_CONFIG_PATH) -> LiveConfig:
    with path.open(encoding="utf-8") as f:
        return LiveConfig.model_validate(yaml.safe_load(f))


def build_live_service(settings: Settings, llm: LLM) -> AskService:
    """The API's service over the public index, with no tracing at all."""
    from mifid_compass.generation.config import load_generation_config
    from mifid_compass.generation.pipeline import build_pipeline
    from mifid_compass.retrieval.layered import load_retrieval_config

    pipeline = build_pipeline(settings, load_retrieval_config(settings.retrieval_config_path))
    gcfg = load_generation_config(settings.generation_config_path)
    generator = AnswerGenerator(llm, gcfg, pipeline.retriever, pipeline.titles)
    return AskService(generator, pipeline.retriever, Tracer(),
                      ObservabilityConfig(enabled=False, capture_content=False),
                      pipeline.collection, closers=[pipeline.close])  # fmt: skip


def answer_html(
    question: str, service: AskService, live: LiveConfig, demo: DemoConfig, manifest: Manifest
) -> str:
    """The answer to show, or a message saying why there is none.

    Errors of the platform (GPU quota, time limit) are not caught: Gradio shows its own message.
    """
    question = question.strip()
    if len(question) < MIN_QUESTION_CHARS:
        return message_html(TOO_SHORT)
    if len(question) > live.max_question_chars:
        return message_html(TOO_LONG.format(limit=live.max_question_chars))
    try:
        response = service.ask(AskRequest(question=question))
        return render(response, demo, manifest)
    except LLMTruncatedError:
        log.warning("answer cut at the token limit")
        return message_html(CUT)
    except (AnswerParseError, LLMEmptyResponseError) as e:
        log.warning("unusable answer: %s", type(e).__name__)
        return message_html(UNREADABLE)
    except PublishError:
        # not expected: the public index holds no text that cannot be shown
        log.error("the answer copies a text that cannot be reproduced")
        return message_html(demo.withheld_notice)


def message_html(text: str) -> str:
    return f'<p class="mc-message" role="status">{html.escape(text)}</p>'


def render(response: AskResponse, demo: DemoConfig, manifest: Manifest) -> str:
    """Answer and sources as HTML. Every text is escaped: none of it is trusted markup."""
    result = response.result
    citations = [public_citation(c, response, demo, manifest, result.answer)
                 for c in result.citations]  # fmt: skip
    known = {c.source_id for c in citations}
    body = "".join(f"<p>{_inline(p, known)}</p>" for p in result.answer.split("\n") if p.strip())
    status = status_line(result).replace("local:", "", 1)  # the provider means nothing here
    meta = f"{status} · {response.timings.total_ms / 1000:.0f} s"
    sources = "".join(_source_html(c) for c in citations)
    if sources:
        sources = f'<h3>Fuentes citadas</h3><div class="mc-sources">{sources}</div>'
    return (f'<article class="mc-answer">{body}<p class="mc-meta">{html.escape(meta)}</p>'
            f"{sources}</article>")  # fmt: skip


def _inline(text: str, known: set[str]) -> str:
    def marker(m: re.Match[str]) -> str:
        sid = m.group(1)
        return f'<a class="mc-cite" href="#mc-{sid}">{sid}</a>' if sid in known else m.group(0)

    return _MARKER.sub(marker, _BOLD.sub(r"<strong>\1</strong>", html.escape(text.strip())))


def _source_html(c: DemoCitation) -> str:
    link = ""
    if c.url:
        link = (f'<p><a href="{html.escape(c.url)}" target="_blank" rel="noopener noreferrer">'
                "Ver el documento oficial</a></p>")  # fmt: skip
    text = f"<blockquote>{_highlighted(c)}</blockquote>" if c.text is not None else ""
    head = html.escape(f"{c.title}, {c.citation}")
    sid = html.escape(c.source_id)
    # the id is inside the closed part: browsers open it when a marker links to it
    return (f"<details><summary><strong>{sid}</strong> {head} <small>{html.escape(c.layer)}"
            f'</small></summary><div id="mc-{sid}">{text}{link}</div></details>')  # fmt: skip


def _highlighted(c: DemoCitation) -> str:
    text, out, end = c.text or "", "", 0
    for start, stop in c.highlights:
        out += html.escape(text[end:start]) + f"<mark>{html.escape(text[start:stop])}</mark>"
        end = stop
    return out + html.escape(text[end:])
