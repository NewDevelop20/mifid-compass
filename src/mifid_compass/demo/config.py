"""Typed model of `configs/demo.yaml`."""

from fnmatch import fnmatchcase
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

CONFIG_PATH = Path("configs/demo.yaml")


class DemoQuestion(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9-]+$")
    topic: str = Field(min_length=1)
    question: str = Field(min_length=3)
    note: str | None = None  # what is wrong with the answer, written after reading it


class Publisher(BaseModel):
    """A source whose texts may be reproduced, with the notice its licence asks for."""

    name: str
    docs: list[str] = Field(min_length=1)  # shell patterns over manifest ids
    notice: str

    def covers(self, doc_id: str) -> bool:
        return any(fnmatchcase(doc_id, p) for p in self.docs)


class DemoConfig(BaseModel):
    raw_path: Path
    site_data_path: Path
    metrics_report: Path
    scope_report: Path
    questions: list[DemoQuestion] = Field(min_length=1)
    publishers: list[Publisher]
    withheld_notice: str

    @field_validator("questions")
    @classmethod
    def _unique(cls, v: list[DemoQuestion]) -> list[DemoQuestion]:
        if len({q.id for q in v}) != len(v):
            raise ValueError("duplicate question ids")
        return v

    def publisher_of(self, doc_id: str) -> Publisher | None:
        """Who allows the text of `doc_id` to be shown; None = publish the reference only."""
        return next((p for p in self.publishers if p.covers(doc_id)), None)


def load_demo_config(path: Path = CONFIG_PATH) -> DemoConfig:
    with path.open(encoding="utf-8") as f:
        return DemoConfig.model_validate(yaml.safe_load(f))
