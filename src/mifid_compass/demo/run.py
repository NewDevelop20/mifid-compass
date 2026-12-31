"""Ask the demo questions to the real pipeline and keep the full responses (ADR 0017).

Needs the index and an LLM (one call per question). Each response is saved as soon as it
arrives, so a run stopped by a quota resumes where it stopped (exit code 3). An answer is
asked again if its question, model or prompt version changed, or with --force.

Usage:
    uv run python -m mifid_compass.demo.run [--force]
"""

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx
from pydantic import AwareDatetime, BaseModel, Field

from mifid_compass.api.schemas import AskRequest, AskResponse
from mifid_compass.config import get_settings
from mifid_compass.demo.config import CONFIG_PATH, DemoQuestion, load_demo_config

log = logging.getLogger(__name__)


class RawAnswer(BaseModel):
    asked_at: AwareDatetime
    response: AskResponse


class RawAnswers(BaseModel):
    answers: dict[str, RawAnswer] = Field(default_factory=dict)  # question id -> answer

    @classmethod
    def load(cls, path: Path) -> "RawAnswers":
        if not path.exists():
            return cls()
        return cls.model_validate_json(path.read_text(encoding="utf-8"))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2), encoding="utf-8")


def _is_current(raw: RawAnswer | None, q: DemoQuestion, model: str, prompt_version: str) -> bool:
    if raw is None:
        return False
    r = raw.response.result
    return (r.question, r.model, r.prompt_version) == (q.question, model, prompt_version)


def run(
    questions: Sequence[DemoQuestion],
    ask: Callable[[AskRequest], AskResponse],
    path: Path,
    model: str,
    prompt_version: str,
    force: bool = False,
) -> bool:
    """Answer what is missing, saving after each one. False if a quota (HTTP 429) stopped it."""
    raw = RawAnswers.load(path)
    for q in questions:
        if not force and _is_current(raw.answers.get(q.id), q, model, prompt_version):
            log.info("%-28s kept", q.id)
            continue
        try:
            response = ask(AskRequest(question=q.question))
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 429:
                raise
            log.warning("STOPPED by the LLM quota at %s: run again later to resume", q.id)
            return False
        raw.answers[q.id] = RawAnswer(asked_at=datetime.now(UTC), response=response)
        raw.save(path)
        r = response.result
        log.info("%-28s %s, %d citations", q.id, "abstained" if r.abstained else "answered",
                 len(r.citations))  # fmt: skip
    return True


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--force", action="store_true", help="ask every question again")
    args = parser.parse_args(argv)

    from mifid_compass.api.service import build_service  # heavy: models and index

    cfg = load_demo_config(args.config)
    service = build_service(get_settings())
    try:
        done = run(cfg.questions, service.ask, cfg.raw_path, service.model,
                   service.prompt_version, args.force)  # fmt: skip
    finally:
        service.close()
    return 0 if done else 3


if __name__ == "__main__":
    sys.exit(main())
