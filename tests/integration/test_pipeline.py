"""The whole system over real legal text: parse -> chunk -> index -> graph -> API.

Only the models are fake: a hashing embedder instead of bge-m3 (no download) and a scripted
LLM instead of a provider (no key). Everything else is the production code, with an embedded
Qdrant store on disk and the configs of the repository.
"""

import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mifid_compass.api.main import create_app
from mifid_compass.api.schemas import AskResponse
from mifid_compass.api.service import AskService, build_service
from mifid_compass.config import Settings
from mifid_compass.eval.holdout import load_holdout
from mifid_compass.eval.retrieval import LeakageError, check_no_leakage
from mifid_compass.index import build, embedder, store
from mifid_compass.ingest import parse
from mifid_compass.llm import FakeLLM
from mifid_compass.retrieval import graph

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ["mifid2-en", "dr-2017-565-en", "dd-2017-593-en"]
SUITABILITY = "What does Article 25(2) of MiFID II require to assess suitability?"
ALGO = "What does Article 17(2) of MiFID II require from firms engaged in algorithmic trading?"


class HashingBGE(embedder.HashingEmbedder):
    """Stands in for BGEM3Embedder, which takes the model name."""

    def __init__(self, model_name: str = "") -> None:
        super().__init__(dim=64)


@pytest.fixture(scope="module")
def data_dir(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """The index, built once with the same commands a user runs."""
    data = tmp_path_factory.mktemp("data")
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(ROOT)
        mp.setenv("MIFID_DATA_DIR", str(data))
        mp.setenv("MIFID_MANIFEST_PATH", str(ROOT / "data/manifest.yaml"))
        for name, sub in (("QDRANT_PATH", "qdrant"), ("DOCSTORE_PATH", "docstore.sqlite")):
            mp.setenv(f"MIFID_{name}", str(data / sub))
        mp.delenv("MIFID_QDRANT_URL", raising=False)
        mp.setattr(embedder, "BGEM3Embedder", HashingBGE)
        assert parse.main(["--only", *SOURCES]) == 0
        assert build.main(["--embedder", "hashing"]) == 0
        assert graph.main(["--out", str(data / "graph.json")]) == 0
        retrieval = (ROOT / "configs/retrieval.yaml").read_text(encoding="utf-8")
        assert "data/index/reference_graph.json" in retrieval
        (data / "retrieval.yaml").write_text(
            retrieval.replace("data/index/reference_graph.json", (data / "graph.json").as_posix()),
            encoding="utf-8",
        )
        mp.setenv("MIFID_RETRIEVAL_CONFIG_PATH", str(data / "retrieval.yaml"))
        yield data


def cite(article: str) -> Callable[[str], str]:
    """An LLM that cites the first source whose citation starts with `article`."""

    def answer(prompt: str) -> str:
        found = re.search(rf"^\[(S\d+)\] [^\n]*· {re.escape(article)}[.;\s]", prompt, re.M)
        assert found, f"{article} is not among the sources given to the LLM"
        return json.dumps({"answer": f"The firm must comply [{found[1]}].", "confidence": "high",
                           "citations": [{"source": found[1], "quote": "q"}]})  # fmt: skip

    return answer


@pytest.fixture
def ask(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., TestClient]]:
    clients: list[TestClient] = []

    def start(llm: Callable[[str], str]) -> TestClient:
        monkeypatch.setattr("mifid_compass.llm.get_llm", lambda settings: FakeLLM(llm))

        def factory() -> AskService:
            return build_service(Settings())

        client = TestClient(create_app(factory))
        client.__enter__()
        clients.append(client)
        return client

    yield start
    for client in clients:
        client.__exit__(None, None, None)


def test_question_to_cited_answer(ask: Callable[..., TestClient]) -> None:
    client = ask(cite("Art. 25"))
    health = client.get("/health")
    assert health.status_code == 200 and health.json()["prompt_version"] == "answer-v2"
    response = client.post("/ask", json={"question": SUITABILITY})
    assert response.status_code == 200, response.text
    body = AskResponse.model_validate(response.json())
    citation = body.result.citations[0]
    assert (citation.doc_id, citation.unit_id) == ("mifid2-en", "art-25")
    assert citation.title == "Directive 2014/65/EU (MiFID II)"
    assert "knowledge and experience" in body.sources[0].text  # the real text of the article
    assert body.result.confidence.value == "high" and not body.result.warnings


def test_out_of_scope_answer_is_refused(ask: Callable[..., TestClient]) -> None:
    response = ask(cite("Art. 17")).post("/ask", json={"question": ALGO})
    result = AskResponse.model_validate(response.json()).result
    assert result.abstained and result.abstention_reason == "out_of_scope"
    assert "negociación algorítmica" in result.answer and result.citations == []


def test_invented_source_is_never_shown(ask: Callable[..., TestClient]) -> None:
    client = ask(lambda _: '{"answer": "Yes [S99].", "confidence": "high"}')
    result = AskResponse.model_validate(client.post("/ask", json={"question": SUITABILITY}).json())
    assert result.result.abstention_reason == "no_valid_citations" and result.sources == []


def test_index_respects_the_holdout(data_dir: Path) -> None:
    settings = Settings()
    holdout = load_holdout(ROOT / "eval/golden/holdout.yaml")
    assert holdout is not None
    client = store.connect(None, settings.qdrant_path)
    try:
        check_no_leakage(client, settings.qdrant_collection, holdout)
        leaked = holdout.model_copy(update={"units": {"mifid2-en": ["art-25"]}})
        with pytest.raises(LeakageError):
            check_no_leakage(client, settings.qdrant_collection, leaked)
    finally:
        client.close()
