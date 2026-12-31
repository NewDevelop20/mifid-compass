"""Scope filter: abstain when an answer rests only on out-of-scope provisions (ADR 0014).

MiFID II, MiFIR and Ley 6/2023 are indexed in full, but v1 covers investor protection only.
Asking the LLM to refuse the other topics was not enough (3 of 3 answered in Phase 6), so
the decision is made here, deterministically, on the resolved citations of the answer.
"""

import re
from collections.abc import Iterable, Mapping
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

from mifid_compass.references import load_acts

_RANGE = re.compile(r"^art-(\d+)\.\.(\d+)$")
_ARTICLE = re.compile(r"^art-(\d+)(?!\d)")
_UNIT = re.compile(r"^[a-z]+-[\w-]+$")


def matches(pattern: str, unit_id: str) -> bool:
    """`unit_id` is the unit of the pattern, or an article in its range (letters included)."""
    if (rng := _RANGE.match(pattern)) is None:
        return pattern == unit_id
    article = _ARTICLE.match(unit_id)
    return article is not None and int(rng[1]) <= int(article[1]) <= int(rng[2])


def _check_units(units: Mapping[str, list[str]]) -> None:
    for act, patterns in units.items():
        for p in patterns:
            rng = _RANGE.match(p)
            if rng is None and not _UNIT.match(p):
                raise ValueError(f"{act}: bad unit pattern {p!r}")
            if rng is not None and int(rng[1]) >= int(rng[2]):
                raise ValueError(f"{act}: empty range {p!r}")


class Topic(BaseModel):
    id: str
    label: str  # shown to the user, in Spanish
    units: dict[str, list[str]] = Field(min_length=1)  # act -> unit patterns

    @field_validator("units")
    @classmethod
    def _valid(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        _check_units(v)
        return v


class Neutral(BaseModel):
    unit_prefixes: list[str] = Field(default_factory=list)
    units: dict[str, list[str]] = Field(default_factory=dict)

    @field_validator("units")
    @classmethod
    def _valid(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        _check_units(v)
        return v


class ScopeConfig(BaseModel):
    enabled: bool = True
    acts_config: Path = Path("configs/eval.yaml")
    message: str
    neutral: Neutral = Field(default_factory=Neutral)
    topics: list[Topic] = Field(min_length=1)


class ScopeFilter:
    def __init__(self, cfg: ScopeConfig, act_of: Mapping[str, str]) -> None:
        self.cfg = cfg
        self._act_of = act_of  # doc_id -> act

    @classmethod
    def from_file(cls, path: Path) -> "ScopeFilter | None":
        """The configured filter; None when it is disabled. A missing file is an error."""
        with path.open(encoding="utf-8") as f:
            cfg = ScopeConfig.model_validate(yaml.safe_load(f))
        if not cfg.enabled:
            return None
        acts = load_acts(cfg.acts_config)
        used = {a for t in cfg.topics for a in t.units} | set(cfg.neutral.units)
        if unknown := used - set(acts):
            raise ValueError(f"{path}: unknown acts {sorted(unknown)}")
        return cls(cfg, {d: act for act, spec in acts.items() for d in spec.doc_ids})

    def topic_of(self, doc_id: str, unit_id: str) -> Topic | None:
        """The out-of-scope topic of a unit, if any."""
        act = self._act_of.get(doc_id, doc_id)
        for topic in self.cfg.topics:
            if any(matches(p, unit_id) for p in topic.units.get(act, [])):
                return topic
        return None

    def is_neutral(self, doc_id: str, unit_id: str) -> bool:
        act = self._act_of.get(doc_id, doc_id)
        neutral = self.cfg.neutral
        return unit_id.startswith(tuple(neutral.unit_prefixes)) or any(
            matches(p, unit_id) for p in neutral.units.get(act, [])
        )

    def rejects(self, cited: Iterable[tuple[str, str]]) -> list[Topic]:
        """Topics of an answer citing these (doc_id, unit_id), if it must be rejected.

        Empty list = the answer stands: it cites an in-scope unit, or nothing out of scope.
        """
        topics: dict[str, Topic] = {}
        for doc_id, unit_id in cited:
            topic = self.topic_of(doc_id, unit_id)
            if topic is not None:
                topics[topic.id] = topic
            elif not self.is_neutral(doc_id, unit_id):
                return []
        return list(topics.values())

    def message(self, topics: Iterable[Topic]) -> str:
        return self.cfg.message.format(topics="; ".join(t.label for t in topics))
