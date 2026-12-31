"""Live demo: what a visitor sees, and what the public copy of the index may contain."""

import json
from pathlib import Path

import pytest
import yaml

from mifid_compass.api.schemas import AskRequest
from mifid_compass.api.service import AskService
from mifid_compass.chunking.structural import ChunkingConfig
from mifid_compass.config import Settings
from mifid_compass.demo import bundle as bundle_module
from mifid_compass.demo.bundle import CONFIGS, bundle
from mifid_compass.demo.config import load_demo_config
from mifid_compass.demo.live import (
    CUT,
    TOO_LONG,
    TOO_SHORT,
    UNREADABLE,
    answer_html,
    load_live_config,
)
from mifid_compass.generation.answer import AnswerGenerator
from mifid_compass.index import store
from mifid_compass.index.build import build_index
from mifid_compass.index.docstore import DocStore
from mifid_compass.index.embedder import HashingEmbedder
from mifid_compass.ingest.manifest import Layer, load_manifest
from mifid_compass.llm import Completion
from mifid_compass.llm.local import LocalLLM
from mifid_compass.observability import ObservabilityConfig, Tracer
from mifid_compass.retrieval.hybrid import Hit, search
from tests.test_index import make_doc

DEMO, LIVE = load_demo_config(), load_live_config()
MANIFEST = load_manifest(Path("data/manifest.yaml"))
QUESTION = "¿Qué información debe obtener la empresa?"
LAW_TEXT = "Las empresas obtendrán información <sobre> el cliente."
CNMV_TEXT = "Criterio reservado de la CNMV sobre la información del cliente."


def _index(settings: Settings) -> None:
    """A small index with one public document and one from the CNMV."""
    client = store.connect(path=settings.qdrant_path)
    docstore = DocStore(settings.docstore_path)
    docs = [make_doc("mifid2-es", Layer.LEVEL_1, "es", {"25": [LAW_TEXT]}),
            make_doc("cnmv-faq-mifid2-es", Layer.LEVEL_3_QA, "es", {"1": [CNMV_TEXT]})]  # fmt: skip
    build_index(docs, HashingEmbedder(), client, docstore, settings.qdrant_collection,
                ChunkingConfig(max_tokens=12, min_tokens=1))  # fmt: skip
    docstore.close()
    client.close()


def _settings(folder: Path) -> Settings:
    return Settings(qdrant_url=None, qdrant_path=folder / "qdrant",
                    docstore_path=folder / "docstore.sqlite")  # fmt: skip


def _ask(settings: Settings, completion: Completion, question: str = QUESTION) -> str:
    client = store.connect(path=settings.qdrant_path)

    def retriever(q: str, k: int) -> list[Hit]:
        return search(client, settings.qdrant_collection, HashingEmbedder(), q, k=k)

    llm = LocalLLM("org/model", lambda system, prompt: completion)
    service = AskService(AnswerGenerator(llm, retriever=retriever), retriever, Tracer(),
                         ObservabilityConfig(enabled=False))  # fmt: skip
    try:
        return answer_html(question, service, LIVE, DEMO, MANIFEST)
    finally:
        client.close()


def _reply(answer: str) -> Completion:
    return Completion(json.dumps({
        "answer": answer, "citations": [{"source": "S1", "quote": "obtendrán información"}],
        "confidence": "high", "abstained": False,
    }), "stop")  # fmt: skip


@pytest.fixture
def space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    full = _settings(tmp_path / "full")
    _index(full)
    graph = tmp_path / "graph.json"
    graph.write_text(json.dumps({"built_at": "x", "units": 2, "edges": 2, "graph": {
        "mifid2-es:art-25": [["mifid2", "art-24"]],
        "cnmv-faq-mifid2-es:art-1": [["mifid2", "art-25"]],
    }}), "utf-8")  # fmt: skip
    out = tmp_path / "space"
    # an absolute graph path would escape `out`: copy it from a relative one
    monkeypatch.setattr(bundle_module, "GRAPH_PATH", _Graph(graph))
    stats = bundle(full, out)
    assert [(s.kept, s.dropped) for s in stats.values()] == [(1, 1), (2, 2), (1, 1)]
    return out


class _Graph:
    """Reads the test graph, and joins to `out` as the real relative path does."""

    def __init__(self, source: Path) -> None:
        self.source = source

    def read_text(self, encoding: str) -> str:
        return self.source.read_text(encoding)

    def __rtruediv__(self, out: Path) -> Path:
        return out / "data/index/reference_graph.json"


def test_the_public_copy_has_no_withheld_text(space: Path) -> None:
    for path in space.rglob("*"):
        if path.is_file():
            assert b"Criterio reservado" not in path.read_bytes(), path
    graph = json.loads((space / "data/index/reference_graph.json").read_text("utf-8"))
    assert list(graph["graph"]) == ["mifid2-es:art-25"] and graph["edges"] == 1
    assert (space / "app.py").exists() and (space / "src/mifid_compass/demo/live.py").exists()
    assert not (space / "eval").exists() and not (space / ".env").exists()


def test_the_copied_index_answers_with_its_source(space: Path) -> None:
    page = _ask(_settings(space / "data/index"), _reply("**Sí**, <b>toda</b> [S1][S7]."))
    assert "<strong>Sí</strong>, &lt;b&gt;toda&lt;/b&gt;" in page  # markup is never trusted
    assert 'href="#mc-S1"' in page and "S7" not in page
    assert "<mark>obtendrán información</mark> &lt;sobre&gt;" in page
    assert "eur-lex.europa.eu" in page


@pytest.mark.parametrize(
    ("completion", "message"),
    [(Completion('{"answer": "bucle bucle', "length"), CUT),
     (Completion("no es json", "stop"), UNREADABLE)],
)  # fmt: skip
def test_a_failed_answer_becomes_a_message(
    space: Path, completion: Completion, message: str, caplog: pytest.LogCaptureFixture
) -> None:
    page = _ask(_settings(space / "data/index"), completion)
    assert message in page and "mc-answer" not in page
    assert QUESTION not in caplog.text and "bucle" not in caplog.text


def test_the_length_of_the_question_is_checked_before_using_the_gpu(space: Path) -> None:
    settings = _settings(space / "data/index")
    assert TOO_SHORT in _ask(settings, _reply("x"), "  a ")
    long = "a" * (LIVE.max_question_chars + 1)
    assert TOO_LONG.format(limit=LIVE.max_question_chars) in _ask(settings, _reply("x"), long)
    AskRequest(question="a" * LIVE.max_question_chars)  # the service accepts the longest one


def test_platform_errors_reach_gradio(space: Path) -> None:
    class QuotaError(Exception): ...

    def no_gpu(system: str, prompt: str) -> Completion:
        raise QuotaError

    settings = _settings(space / "data/index")
    client = store.connect(path=settings.qdrant_path)

    def retriever(q: str, k: int) -> list[Hit]:
        return search(client, settings.qdrant_collection, HashingEmbedder(), q, k=k)

    service = AskService(AnswerGenerator(LocalLLM("m", no_gpu), retriever=retriever), retriever,
                         Tracer(), ObservabilityConfig(enabled=False))  # fmt: skip
    with pytest.raises(QuotaError):
        answer_html(QUESTION, service, LIVE, DEMO, MANIFEST)
    client.close()


def test_space_settings_agree_with_the_configs() -> None:
    readme = Path("demo/live/README.md").read_text("utf-8")
    meta = yaml.safe_load(readme.split("---")[1])
    assert LIVE.model in meta["models"]
    assert len(meta["short_description"]) <= 60  # limit of the Hub
    assert LIVE.example_questions(DEMO)
    assert all(Path(f"configs/{name}.yaml").exists() for name in CONFIGS)
    assert "transformers==5.27.1" in Path("demo/live/requirements.txt").read_text("utf-8")
