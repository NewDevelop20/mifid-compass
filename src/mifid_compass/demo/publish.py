"""Turn the saved responses into the data file of the static page (ADR 0017). No LLM calls.

What may be public is decided here:

- the text and quotes of a source are kept only if its publisher allows reuse
  (`publishers` in configs/demo.yaml); any other source becomes a reference with a link;
- an answer that copies a long passage of a withheld source stops the export;
- a quote is highlighted only if it appears literally in the text the LLM saw; if the LLM
  shortened it with an ellipsis or joined several lines, every fragment must appear, in order.

Usage:
    uv run python -m mifid_compass.demo.publish
"""

import argparse
import json
import logging
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import AwareDatetime, BaseModel

from mifid_compass.api.client import LAYER_LABELS
from mifid_compass.api.schemas import AskResponse
from mifid_compass.config import get_settings
from mifid_compass.demo.config import CONFIG_PATH, DemoConfig, DemoQuestion, load_demo_config
from mifid_compass.demo.run import RawAnswer, RawAnswers
from mifid_compass.generation.schema import Citation, Confidence
from mifid_compass.ingest.manifest import Manifest, load_manifest

log = logging.getLogger(__name__)

# Longest run of words an answer may share with a source that cannot be reproduced. Legal
# phrases repeat across documents, so short runs mean nothing.
MAX_SHARED_WORDS = 15

_GAP = re.compile(r"\[?(?:\.{3}|…)\]?|\n")
_QUOTES = re.compile("[\"'“”«»‘’]")


class PublishError(ValueError):
    """The responses cannot be published as they are."""


class DemoCitation(BaseModel):
    source_id: str
    title: str
    citation: str
    layer: str  # label shown to the user
    language: str
    url: str | None
    publisher: str | None  # None: the text is withheld
    quote: str = ""
    highlights: list[tuple[int, int]] = []  # [start, end) of the quote in `text`
    text: str | None = None


class DemoExample(BaseModel):
    id: str
    topic: str
    question: str
    answer: str
    abstained: bool
    abstention_reason: str | None
    confidence: Confidence
    citations: list[DemoCitation]
    source_count: int
    seconds: float
    note: str | None  # the author's comment on a flawed answer


class DemoMetrics(BaseModel):
    questions: int
    faithfulness: float
    answer_correctness: float
    false_abstention: float
    scope_rejected: int
    scope_questions: int


class DemoData(BaseModel):
    generated_at: AwareDatetime
    model: str
    prompt_version: str
    metrics: DemoMetrics
    notices: dict[str, str]  # publisher -> notice
    withheld_notice: str
    examples: list[DemoExample]


def find_quote(quote: str, text: str) -> list[tuple[int, int]]:
    """Where the quote is in the text, one span per fragment; empty if any is missing.

    Case, spacing and the style of quote marks are ignored; the words are not.
    """
    spans: list[tuple[int, int]] = []
    start = 0
    for fragment in _GAP.split(quote):
        words = fragment.strip(" .\n\t").split()
        if not words:
            continue
        pattern = r"\s+".join(_QUOTES.sub("[\"'“”«»‘’]", re.escape(w)) for w in words)
        match = re.compile(pattern, re.IGNORECASE).search(text, start)
        if match is None:
            return []
        spans.append(match.span())
        start = match.end()
    return spans


def shared_run(a: str, b: str) -> int:
    """Words of the longest passage that `a` and `b` have in common."""
    x, y = (re.findall(r"\w+", t.casefold()) for t in (a, b))
    best, previous = 0, [0] * (len(y) + 1)
    for word in x:
        current = [0] * (len(y) + 1)
        for j, other in enumerate(y):
            if word == other:
                current[j + 1] = previous[j] + 1
        best, previous = max(best, *current), current
    return best


def public_citation(
    c: Citation, response: AskResponse, cfg: DemoConfig, manifest: Manifest, answer: str
) -> DemoCitation:
    text = next(s.text for s in response.sources if s.source_id == c.source_id)
    url = manifest.get(c.doc_id).url
    publisher = cfg.publisher_of(c.doc_id)
    out = DemoCitation(source_id=c.source_id, title=c.title, citation=c.citation,
                       layer=LAYER_LABELS.get(c.layer, c.layer), language=c.language,
                       url=str(url) if url else None,
                       publisher=publisher.name if publisher else None)  # fmt: skip
    if publisher is None:
        if (n := shared_run(answer, text)) > MAX_SHARED_WORDS:
            raise PublishError(f"the answer copies {n} words in a row from {c.label}, "
                               "which cannot be reproduced")  # fmt: skip
        return out
    return out.model_copy(update={"text": text, "quote": c.quote,
                                  "highlights": find_quote(c.quote, text)})  # fmt: skip


def build_example(
    q: DemoQuestion, raw: RawAnswer, cfg: DemoConfig, manifest: Manifest
) -> DemoExample:
    r = raw.response.result
    if r.question != q.question:
        raise PublishError(f"{q.id}: the question changed after it was answered; run demo.run")
    return DemoExample(
        id=q.id, topic=q.topic, question=q.question, answer=r.answer, abstained=r.abstained,
        abstention_reason=r.abstention_reason, confidence=r.confidence,
        citations=[public_citation(c, raw.response, cfg, manifest, r.answer) for c in r.citations],
        source_count=r.source_count, seconds=round(raw.response.timings.total_ms / 1000, 1),
        note=q.note,
    )  # fmt: skip


def read_metrics(generation: Mapping[str, Any], scope: Mapping[str, Any]) -> DemoMetrics:
    golden = generation["summary"]["golden"]
    rejection = scope["summary"]["correct_rejection"]
    return DemoMetrics(
        questions=golden["answer_correctness"]["n"],
        faithfulness=golden["faithfulness"]["mean"],
        answer_correctness=golden["answer_correctness"]["mean"],
        false_abstention=golden["false_abstention"]["mean"],
        scope_rejected=rejection["rejected"],
        scope_questions=rejection["n"],
    )


def build_data(
    cfg: DemoConfig, raw: RawAnswers, manifest: Manifest, metrics: DemoMetrics
) -> DemoData:
    if missing := [q.id for q in cfg.questions if q.id not in raw.answers]:
        raise PublishError(f"questions without an answer: {', '.join(missing)}; run demo.run")
    answers = [raw.answers[q.id] for q in cfg.questions]
    setups = {(a.response.result.model, a.response.result.prompt_version) for a in answers}
    if len(setups) > 1:
        raise PublishError(f"answers from different setups: {sorted(setups)}; run demo.run")
    [(model, prompt_version)] = setups
    return DemoData(
        generated_at=max(a.asked_at for a in answers),
        model=model.split(":", 1)[-1],
        prompt_version=prompt_version,
        metrics=metrics,
        notices={p.name: p.notice for p in cfg.publishers},
        withheld_notice=cfg.withheld_notice,
        examples=[build_example(q, a, cfg, manifest)
                  for q, a in zip(cfg.questions, answers, strict=True)],
    )  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    args = parser.parse_args(argv)
    cfg = load_demo_config(args.config)
    metrics = read_metrics(json.loads(cfg.metrics_report.read_text(encoding="utf-8")),
                           json.loads(cfg.scope_report.read_text(encoding="utf-8")))  # fmt: skip
    try:
        data = build_data(cfg, RawAnswers.load(cfg.raw_path),
                          load_manifest(get_settings().manifest_path), metrics)  # fmt: skip
    except PublishError as e:
        log.error("%s", e)
        return 1
    cfg.site_data_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.site_data_path.write_text(data.model_dump_json(indent=2) + "\n", encoding="utf-8")
    cited = [c for e in data.examples for c in e.citations]
    log.info("%s: %d examples, %d citations (%d without text), %d/%d quotes literal",
             cfg.site_data_path, len(data.examples), len(cited),
             sum(c.publisher is None for c in cited), sum(bool(c.highlights) for c in cited),
             sum(bool(c.quote) for c in cited))  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
