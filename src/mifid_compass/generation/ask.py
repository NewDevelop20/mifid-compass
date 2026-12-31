"""Ask MiFID Compass a question from the command line: retrieval + cited answer.

Usage:
    uv run python -m mifid_compass.generation.ask "¿Qué información debe recabar una empresa
        para evaluar la idoneidad?" [-k 10] [--json] [--show-context]

The LLM is the configured provider (MIFID_LLM_PROVIDER, see .env.example); retrieval uses
configs/retrieval.yaml and generation configs/generation.yaml.
"""

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from mifid_compass.config import get_settings
from mifid_compass.generation.answer import AnswerGenerator, AnswerParseError
from mifid_compass.generation.config import load_generation_config
from mifid_compass.generation.context import Source
from mifid_compass.generation.pipeline import MissingCollectionError, build_pipeline
from mifid_compass.generation.schema import GeneratedAnswer
from mifid_compass.llm import LLMEmptyResponseError, LLMTruncatedError, get_llm

log = logging.getLogger("mifid_compass.ask")


def format_answer(result: GeneratedAnswer) -> str:
    lines = [result.answer, ""]
    if result.citations:
        lines.append("Fuentes:")
        for c in result.citations:
            lines.append(f"  [{c.source_id}] {c.label}  ({c.layer}, {c.language})")
            if c.quote:
                lines.append(f"       «{c.quote}»")
    status = "abstención" if result.abstained else "respuesta"
    reason = f" ({result.abstention_reason})" if result.abstention_reason else ""
    lines.append(f"\n[{status}{reason} · confianza: {result.confidence.value} · "
                 f"{result.model} · {result.prompt_version}]")  # fmt: skip
    lines += [f"[aviso] {w}" for w in result.warnings]
    return "\n".join(lines)


def format_sources(sources: Sequence[Source]) -> str:
    out = []
    for s in sources:
        preview = s.text[:300].replace("\n", " ")
        out.append(f"[{s.id}] {s.title} · {s.citation} ({s.layer}, {s.language})\n    {preview}…")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Answer a question with cited sources.")
    parser.add_argument("question")
    parser.add_argument("-k", type=int, default=None, help="chunks retrieved (default: config k)")
    parser.add_argument("--json", action="store_true", help="print the answer as JSON")
    parser.add_argument("--show-context", action="store_true", help="print the sources given")
    parser.add_argument("--retrieval-config", type=Path, default=Path("configs/retrieval.yaml"))
    parser.add_argument("--generation-config", type=Path,
                        default=Path("configs/generation.yaml"))  # fmt: skip
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    from mifid_compass.retrieval.layered import load_retrieval_config

    settings = get_settings()
    gcfg = load_generation_config(args.generation_config)
    if args.k is not None:
        gcfg = gcfg.model_copy(update={"k": args.k})
    rcfg = load_retrieval_config(args.retrieval_config)
    llm = get_llm(settings)
    try:
        pipeline = build_pipeline(settings, rcfg, llm)
    except MissingCollectionError as e:
        log.error("%s", e)
        return 1
    generator = AnswerGenerator(llm, gcfg, pipeline.retriever, pipeline.titles)
    try:
        result = generator.answer(args.question)
    except (LLMTruncatedError, LLMEmptyResponseError, AnswerParseError) as e:
        log.error("%s", e)
        return 2
    finally:
        pipeline.close()
    if args.show_context:
        print(format_sources(generator.last_sources), end="\n\n")
    print(result.model_dump_json(indent=2) if args.json else format_answer(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
