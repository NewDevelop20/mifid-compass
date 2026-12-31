"""Typed model of `data/manifest.yaml`: the list of regulatory sources to ingest."""

from datetime import date
from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, HttpUrl, model_validator


class Layer(StrEnum):
    LEVEL_1 = "level_1"  # Directives / Regulations
    LEVEL_2 = "level_2"  # Delegated acts
    LEVEL_3_GUIDELINES = "level_3_guidelines"
    LEVEL_3_QA = "level_3_qa"
    NATIONAL = "national"


class SourceFormat(StrEnum):
    HTML = "html"
    PDF = "pdf"
    MD = "md"


class Status(StrEnum):
    IN_FORCE = "in_force"
    SUPERSEDED = "superseded"  # replaced by later rules (e.g. MiFID I guidance)
    REPEALED = "repealed"


class IndexScope(StrEnum):
    CORE = "core"  # v1 scope: MiFID II investor protection - indexed by default
    EXTENDED = "extended"  # other topics/regulations - indexed with --scope all
    NONE = "none"  # parsed but never indexed (duplicates, repealed texts)


class ParserName(StrEnum):
    BOE_HTML = "boe_html"
    EURLEX_MD = "eurlex_md"
    ESMA_GUIDELINES_PDF = "esma_guidelines_pdf"
    ESMA_QA_PDF = "esma_qa_pdf"
    CNMV_QA_PDF = "cnmv_qa_pdf"
    ESMA_QA_MD = "esma_qa_md"


class Source(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]*$")
    title: str
    layer: Layer
    format: SourceFormat
    language: str = Field(pattern=r"^[a-z]{2}$")
    url: HttpUrl | None = None
    version_date: date | None = None
    parser: ParserName | None = None
    # File committed to the repo (e.g. EUR-Lex exports in sources/), used instead of `url`.
    local_path: Path | None = None
    # Original OJ text of a consolidated act: its recitals (consolidations drop them).
    recitals_from: Path | None = None
    regulation: str | None = None  # "MiFID II", "MiFIR", "EMIR", ...
    status: Status = Status.IN_FORCE
    index_scope: IndexScope = IndexScope.CORE
    notes: str | None = None

    @property
    def filename(self) -> str:
        return f"{self.id}.{self.format.value}"


class Manifest(BaseModel):
    sources: list[Source]

    @model_validator(mode="after")
    def _unique_ids(self) -> "Manifest":
        ids = [s.id for s in self.sources]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"Duplicate source ids in manifest: {sorted(dupes)}")
        return self

    def get(self, source_id: str) -> Source:
        for s in self.sources:
            if s.id == source_id:
                return s
        raise KeyError(source_id)


def load_manifest(path: Path) -> Manifest:
    with path.open(encoding="utf-8") as f:
        return Manifest.model_validate(yaml.safe_load(f))
