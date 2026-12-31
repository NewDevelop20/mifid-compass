"""MiFID Compass live demo: a Gradio page on a Hugging Face ZeroGPU Space (ADR 0019).

Only the wiring is here; what the visitor sees is decided in `mifid_compass.demo.live`. The
models load at start-up, as ZeroGPU recommends. Retrieval runs on the CPU, so a question only
spends GPU quota while the model writes.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)  # the configs use paths relative to the root
sys.path.insert(0, str(ROOT / "src"))

import gradio as gr  # noqa: E402
import spaces  # noqa: E402

from mifid_compass.config import Settings  # noqa: E402
from mifid_compass.demo.config import load_demo_config  # noqa: E402
from mifid_compass.demo.live import (  # noqa: E402
    answer_html,
    build_live_service,
    load_live_config,
)
from mifid_compass.ingest.manifest import load_manifest  # noqa: E402
from mifid_compass.llm import Completion  # noqa: E402
from mifid_compass.llm.local import LocalLLM, load_generator  # noqa: E402

LIVE, DEMO = load_live_config(), load_demo_config()
SETTINGS = Settings()
MANIFEST = load_manifest(SETTINGS.manifest_path)
GENERATE = load_generator(LIVE.model, LIVE.revision, LIVE.max_new_tokens)


@spaces.GPU(duration=LIVE.gpu_seconds)
def generate(system: str, prompt: str) -> Completion:
    return GENERATE(system, prompt)


SERVICE = build_live_service(SETTINGS, LocalLLM(LIVE.model, generate))


def ask(question: str) -> str:
    return answer_html(question, SERVICE, LIVE, DEMO, MANIFEST)


INTRO = """# MiFID Compass
Pregunta sobre la protección del inversor en MiFID II. Cada respuesta cita sus fuentes, y si las
fuentes no bastan o el tema queda fuera de alcance, lo dice. No incluye los criterios de la CNMV,
porque no tienen licencia de reutilización.

**No es asesoramiento jurídico ni de inversión**, y el modelo puede equivocarse. No escribas datos
personales. La GPU gratuita tiene un límite diario por visitante."""

CSS = """
.gradio-container {max-width: 860px !important; margin: 0 auto !important}
.mc-answer {font-size: 1.05rem; line-height: 1.6}
.mc-answer p {margin: 0 0 .8em}
.mc-cite {font-weight: 650; padding: 0 .35em; border-radius: 4px; text-decoration: none;
  background: var(--color-accent-soft)}
.mc-meta {opacity: .75; font-size: .9rem}
.mc-sources details {border-top: 1px solid var(--border-color-primary); padding: .7em 0}
.mc-sources summary {cursor: pointer}
.mc-sources div {scroll-margin-top: 5em}
.mc-sources blockquote {white-space: pre-wrap; max-height: 22em; overflow: auto; margin: .7em 0;
  padding-left: 1em; border-left: 3px solid var(--border-color-primary)}
.mc-sources mark {background: #ffe04a; color: #14172b}
.mc-message {padding: .8em 1em; border-radius: 6px; background: var(--color-accent-soft)}
"""

with gr.Blocks(title="MiFID Compass", analytics_enabled=False) as page:
    gr.Markdown(INTRO)
    question = gr.Textbox(label="Pregunta", lines=3, max_length=LIVE.max_question_chars,
                          placeholder="Escribe tu pregunta en español o en inglés")  # fmt: skip
    button = gr.Button("Preguntar", variant="primary")
    # the examples only fill the box: they would spend the visitor's quota otherwise
    gr.Examples(LIVE.example_questions(DEMO), question, label="Ejemplos")
    answer = gr.HTML(label="Respuesta", min_height=120)
    with gr.Accordion("Origen de los textos", open=False):
        gr.Markdown("\n\n".join(p.notice for p in DEMO.publishers))
    gr.on([button.click, question.submit], ask, question, answer, concurrency_limit=1,
          api_visibility="private")  # fmt: skip

if __name__ == "__main__":
    page.queue(max_size=20).launch(css=CSS, footer_links=["gradio", "settings"])
