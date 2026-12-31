"""Normalised document schema shared by every parser (BOE, EUR-Lex, ESMA PDFs, Q&As).

A `LegalDocument` is a flat, ordered list of `LegalUnit`s (article, provision, recital,
preamble part...). Each unit keeps its position in the legal hierarchy and a list of
paragraphs carrying a citation reference (e.g. ``"1.a"`` for paragraph 1, point a), so
chunking can follow legal structure and answers can cite at paragraph level.
"""

from datetime import date
from enum import StrEnum

from pydantic import BaseModel, Field

from mifid_compass.ingest.manifest import Layer


class UnitKind(StrEnum):
    PREAMBLE = "preamble"
    RECITAL = "recital"
    ARTICLE = "article"
    ADDITIONAL_PROVISION = "additional_provision"
    TRANSITIONAL_PROVISION = "transitional_provision"
    REPEALING_PROVISION = "repealing_provision"
    FINAL_PROVISION = "final_provision"
    ANNEX = "annex"
    GUIDELINE = "guideline"  # a headed section of supervisory guidelines (numbered ¶s)
    QA = "qa"  # one question-answer pair; `title` holds the question


class HierarchyLevel(StrEnum):
    BOOK = "book"
    TITLE = "title"
    CHAPTER = "chapter"
    SECTION = "section"
    SUBSECTION = "subsection"


class HierarchyNode(BaseModel):
    level: HierarchyLevel
    label: str  # e.g. "TÍTULO VIII", "CAPÍTULO I", "Sección 1.ª"
    title: str | None = None  # e.g. "Normas de conducta"


class Link(BaseModel):
    text: str
    href: str


class Paragraph(BaseModel):
    text: str
    label: str | None = None  # label as written: "1", "a", "2.º"
    ref: str | None = None  # full path inside the unit: "1", "1.a", "1.a.2º"
    quoted: bool = False  # text quoted from another act (e.g. amending provisions)
    links: list[Link] = Field(default_factory=list)


class LegalUnit(BaseModel):
    unit_id: str  # stable within the document: "art-7", "da-1", "preamble-II"
    kind: UnitKind
    number: str | None = None  # "7", "25 bis", "primera"
    heading: str  # full heading line as published
    title: str | None = None  # heading without the number: "Documento de la emisión"
    hierarchy: list[HierarchyNode] = Field(default_factory=list)
    paragraphs: list[Paragraph] = Field(default_factory=list)
    amendment_notes: list[str] = Field(default_factory=list)
    anchor: str | None = None  # fragment id in the source HTML, or "p<page>" for PDFs
    version_date: date | None = None  # unit-level "last update" (e.g. each Q&A)

    @property
    def text(self) -> str:
        return "\n".join(p.text for p in self.paragraphs)


class LegalDocument(BaseModel):
    doc_id: str
    title: str
    layer: Layer
    language: str
    source_url: str | None = None
    version_date: date | None = None  # date of the consolidated text, if known
    regulation: str | None = None  # set from the manifest
    status: str = "in_force"
    units: list[LegalUnit]

    def get(self, unit_id: str) -> LegalUnit:
        for u in self.units:
            if u.unit_id == unit_id:
                return u
        raise KeyError(unit_id)
