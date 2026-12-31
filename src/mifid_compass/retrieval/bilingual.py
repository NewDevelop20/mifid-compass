"""Bilingual query: search with the question and with its ES<->EN translation, fused by RRF.

The corpus is mostly English (EU acts, ESMA texts); the Spanish layer is MiFID II ES, the
Ley 6/2023 and the CNMV Q&As. bge-m3 is multilingual, but a question still matches
texts in its own language better, especially through the sparse (lexical) vectors. A
Spanish question is therefore also searched in English (and vice versa), and the two
unit rankings are fused with RRF.

- Translation goes through the swappable LLM layer (`mifid_compass.llm`, Ollama by
  default), with a prompt that keeps act names, article numbers and defined terms.
- Translations are cached in a JSON file keyed by (model, source, target, question), so
  evaluation runs are reproducible and do not call the LLM twice.
- The fusion counts units at act level: mifid2-es:art-25 and mifid2-en:art-25 are the
  same provision found from both sides, so they reinforce each other. The chunks kept are
  those of the list that ranked the unit best.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from pydantic import BaseModel, Field

from mifid_compass.llm import LLM
from mifid_compass.retrieval.citations import query_language
from mifid_compass.retrieval.hybrid import Hit

LANG_NAMES = {"es": "Spanish", "en": "English"}
SYSTEM = (
    "You translate questions about EU and Spanish financial regulation (MiFID II, MiFIR, "
    "the MiFID II Delegated Regulation, the Spanish Ley 6/2023 del Mercado de Valores). "
    "Translate faithfully. Keep the names of acts, article and paragraph numbers, and "
    "defined terms in their usual form in the target language. Answer with the "
    "translation only: no quotes, no notes."
)


class BilingualConfig(BaseModel):
    enabled: bool = False
    k_rrf: int = Field(default=60, gt=0)
    weights: dict[str, float] = Field(default_factory=lambda: {"original": 1.0, "translated": 1.0})
    cache_path: Path = Path("data/cache/translations.json")


def prompt_for(query: str, source: str, target: str) -> str:
    return f"Translate this question from {LANG_NAMES[source]} to {LANG_NAMES[target]}:\n\n{query}"


@dataclass
class QueryTranslator:
    llm: LLM
    cache_path: Path | None = None
    _cache: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.cache_path is not None and self.cache_path.exists():
            self._cache = json.loads(self.cache_path.read_text(encoding="utf-8"))

    def _key(self, query: str, source: str, target: str) -> str:
        return f"{self.llm.name}|{source}>{target}|{query}"

    def translate(self, query: str, source: str | None = None) -> tuple[str, str]:
        """(translation, target language) of `query` into the other language."""
        src = source or query_language(query)
        target = "en" if src == "es" else "es"
        key = self._key(query, src, target)
        if key not in self._cache:
            text = self.llm.complete(prompt_for(query, src, target), system=SYSTEM).strip()
            self._cache[key] = text.strip('"“”«» \n') or query
            self._save()
        return self._cache[key], target

    def _save(self) -> None:
        if self.cache_path is None:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(self._cache, ensure_ascii=False, indent=1),
                                   encoding="utf-8")  # fmt: skip


def fuse_bilingual(
    lists: Mapping[str, Sequence[Hit]],
    act_of: Mapping[str, str],
    weights: Mapping[str, float],
    k_rrf: int,
) -> list[Hit]:
    """Weighted RRF of unit rankings, units identified by (act, unit_id)."""
    scores: dict[tuple[str, str], float] = {}
    best: dict[tuple[str, str], tuple[int, list[Hit]]] = {}
    for name, hits in lists.items():
        units: dict[tuple[str, str], list[Hit]] = {}
        for h in hits:
            units.setdefault((act_of.get(h.chunk.doc_id, h.chunk.doc_id), h.chunk.unit_id),
                             []).append(h)  # fmt: skip
        w = weights.get(name, 1.0)
        for rank, (key, chunks) in enumerate(units.items(), 1):
            scores[key] = scores.get(key, 0.0) + w / (k_rrf + rank)
            if key not in best or rank < best[key][0]:
                best[key] = (rank, chunks)
    order = sorted(scores, key=lambda key: (-scores[key], best[key][0]))
    return [replace(h, score=scores[key]) for key in order for h in best[key][1]]
