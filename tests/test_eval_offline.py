"""Offline benchmark: export of missing prompts, import into the cache, repair turn."""

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

from mifid_compass.eval.offline import (
    OfflineResponse,
    RecordingLLM,
    cache_name,
    collect,
    import_responses,
)
from mifid_compass.generation.answer import AnswerGenerator
from mifid_compass.llm import LLMTruncatedError, OpenAICompatibleLLM
from mifid_compass.llm.cache import CachedLLM
from mifid_compass.retrieval.hybrid import Hit
from tests.test_generation import HITS

MODEL = "org/open-model"
ANSWER = json.dumps({"answer": "Sí [S1].", "citations": [{"source": "S1", "quote": "x"}],
                     "confidence": "high", "abstained": False})  # fmt: skip


def _retriever(question: str, k: int) -> list[Hit]:
    return HITS


def _export(cache: Path) -> list[str]:
    recorder = RecordingLLM(MODEL)
    generator = AnswerGenerator(CachedLLM(recorder, cache), retriever=_retriever)
    return [r.key for r in collect(["¿Q1?", "¿Q2?"], generator, recorder)]


def _line(key: str, text: str, finish: str = "stop") -> str:
    return OfflineResponse(
        key=key, model=cache_name(MODEL), text=text, finish_reason=finish
    ).model_dump_json()


def test_export_import_until_nothing_is_missing(tmp_path: Path) -> None:
    cache = tmp_path / "cache.jsonl"
    first, second = _export(cache)
    assert import_responses([_line(first, ANSWER), _line(second, "no json")], cache)[0] == 2

    # the invalid reply needs a repair turn, a new prompt
    (repair,) = _export(cache)
    assert repair not in {first, second}
    lines = [_line(repair, ANSWER), _line(first, ANSWER)]
    assert import_responses(lines, cache)[:2] == (1, 1)
    assert _export(cache) == []

    # the benchmark builds the provider from the settings: same name, so only cache hits
    llm = CachedLLM(OpenAICompatibleLLM(MODEL, "http://localhost:9/v1", "none"), cache)
    answer = AnswerGenerator(llm, retriever=_retriever).answer("¿Q2?")
    assert not answer.abstained and llm.misses == 0


def test_truncated_answers_are_not_cached(tmp_path: Path) -> None:
    cache = tmp_path / "cache.jsonl"
    key = _export(cache)[0]
    added, _, truncated = import_responses([_line(key, "{", "length")], cache)
    assert added == 0 and [t.key for t in truncated] == [key]
    assert key in _export(cache)


def test_a_kept_truncated_answer_counts_as_an_error(tmp_path: Path) -> None:
    cache = tmp_path / "cache.jsonl"
    first, second = _export(cache)
    lines = [_line(first, "{", "length"), _line(second, ANSWER)]
    added, _, truncated = import_responses(lines, cache, keep_truncated=True)
    assert added == 2 and [t.key for t in truncated] == [first]
    assert _export(cache) == []

    llm = CachedLLM(OpenAICompatibleLLM(MODEL, "http://localhost:9/v1", "none"), cache)
    with pytest.raises(LLMTruncatedError):
        AnswerGenerator(llm, retriever=_retriever).answer("¿Q1?")


def _script(name: str) -> ModuleType:
    path = Path(__file__).resolve().parents[1] / f"scripts/{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_script_resumes_and_checks_the_model() -> None:
    script = _script("generate_offline")
    requests = [{"key": k, "model": cache_name(MODEL)} for k in "ab"]
    assert script.pending(requests, [{"key": "a"}], MODEL) == requests[1:]
    with pytest.raises(SystemExit, match="exported for"):
        script.pending(requests, [], "other/model")


def test_kaggle_bundle_is_private(tmp_path: Path) -> None:
    requests = tmp_path / "requests.jsonl"
    requests.write_text("{}\n", "utf-8")
    dataset, kernel = _script("kaggle_bundle").bundle(
        requests, "someone", MODEL, "abc123", "open-v2", tmp_path / "out", prefill_chunk_size=256
    )
    meta = json.loads((kernel / "kernel-metadata.json").read_text("utf-8"))
    dataset_id = json.loads((dataset / "dataset-metadata.json").read_text("utf-8"))["id"]
    assert meta["is_private"] == "true" and meta["dataset_sources"] == [dataset_id]
    assert (dataset / "generate_offline.py").exists()
    runner = (kernel / "run.py").read_text("utf-8")
    compile(runner, "run.py", "exec")
    assert repr(MODEL) in runner and "'abc123'" in runner
    assert '"--prefill-chunk-size", "256"' in runner
