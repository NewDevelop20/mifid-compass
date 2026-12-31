"""Cross-reference graph (unit -> units it cites) and context expansion (ADR 0009).

Legal provisions lean on each other: Article 24(4) of MiFID II is specified by Article 50
of the Delegated Regulation, a Q&A answer cites the articles it interprets. The graph
records, for every parsed unit, the units of the corpus it cites:

- citations in its paragraphs, resolved by the shared extractor
  (`mifid_compass.references`). Inside an act, a bare "Article 16(3)" or "Article 24 of
  this Directive" belongs to that act (``default_act``);
- links of its paragraphs (only the BOE text of Ley 6/2023 has them), when the link text
  names an article and the link points to an act of the corpus. The target act is
  recognised from the "number/year" in the link texts that point to the same BOE / DOUE id.

Built once from data/processed with ``python -m mifid_compass.retrieval.graph`` and saved
as JSON in data/index/reference_graph.json: ``{"doc_id:unit_id": [[act, unit_id], ...]}``.

Expansion: after retrieval, the units cited by the first `seeds` result units are added
right after those seeds (or at the end), at most `max_added` units. A cited unit already
in the results lower down is moved up (`promote`, default) or left where it is.
Targets are fetched from the collection, so a held-out unit never enters
an evaluation index through the graph.
"""

import argparse
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field
from qdrant_client import QdrantClient

from mifid_compass.config import get_settings
from mifid_compass.ingest.manifest import Layer
from mifid_compass.ingest.schema import LegalDocument
from mifid_compass.references import Act, ReferenceExtractor, load_acts
from mifid_compass.retrieval.citations import fetch_unit_chunks
from mifid_compass.retrieval.hybrid import Hit

UnitKey = tuple[str, str]  # (act, unit_id)

_LINK_ID_RE = re.compile(r"id=((?:BOE|DOUE)-[A-Z]-[\d-]+)")
_LINK_ARTICLE_RE = re.compile(r"\bart[ií]culos?\s+(\d{1,3}(?:\s?(?:bis|ter|[a-z]))?)\b", re.I)
_NUMBER_RE = re.compile(r"(\d{1,4})\s*/\s*(\d{1,4})")


class InsertAt(StrEnum):
    AFTER_SEEDS = "after_seeds"
    END = "end"


class ExpansionConfig(BaseModel):
    enabled: bool = False
    graph_path: Path = Path("data/index/reference_graph.json")
    seeds: int = Field(default=5, gt=0)  # first result units whose citations are followed
    max_added: int = Field(default=5, gt=0)  # units added at most
    chunks_per_unit: int = Field(default=1, gt=0)
    insert: InsertAt = InsertAt.AFTER_SEEDS
    # a cited unit already further down the results is moved up (True) or left (False)
    promote: bool = True
    # only add (or promote) cited units of these layers; None = any layer. E.g.
    # [level_1, level_2] keeps the EU provisions a seed cites and skips the national ones
    target_layers: list[Layer] | None = None


# --- building --------------------------------------------------------------------------------


def _act_numbers(acts: Mapping[str, Act]) -> dict[tuple[str, str], str]:
    """("2014", "65") / ("65", "2014") -> act, from the numbers in the aliases."""
    out: dict[tuple[str, str], str] = {}
    for act, spec in acts.items():
        for alias in spec.aliases:
            for a, b in _NUMBER_RE.findall(alias):
                out[(a, b)] = out[(b, a)] = act
    return out


def link_acts(docs: Iterable[LegalDocument], acts: Mapping[str, Act]) -> dict[str, str]:
    """BOE / DOUE id of a link target -> act of the corpus, recognised from link texts."""
    numbers = _act_numbers(acts)
    out: dict[str, str] = {}
    for doc in docs:
        for unit in doc.units:
            for p in unit.paragraphs:
                for link in p.links:
                    m = _LINK_ID_RE.search(link.href)
                    if not m or m.group(1) in out:
                        continue
                    for a, b in _NUMBER_RE.findall(link.text):
                        if (a, b) in numbers:
                            out[m.group(1)] = numbers[(a, b)]
                            break
    return out


def build_graph(docs: Sequence[LegalDocument], acts: Mapping[str, Act]) -> dict[str, list[UnitKey]]:
    """`doc_id:unit_id` -> cited (act, unit_id), in order of first citation, no self-loops."""
    extractor = ReferenceExtractor(acts)
    act_of = {d: act for act, spec in acts.items() for d in spec.doc_ids}
    known: dict[str, set[str]] = {}
    for doc in docs:
        if doc.doc_id in act_of:
            known.setdefault(act_of[doc.doc_id], set()).update(u.unit_id for u in doc.units)
    targets_by_link = link_acts(docs, acts)
    graph: dict[str, list[UnitKey]] = {}
    for doc in docs:
        own = act_of.get(doc.doc_id)
        for unit in doc.units:
            edges: dict[UnitKey, None] = {}
            for p in unit.paragraphs:
                for ref in extractor.extract(p.text, default_act=own).resolved:
                    edges.setdefault((ref.act, ref.unit_id), None)
                for link in p.links:
                    m = _LINK_ID_RE.search(link.href)
                    art = _LINK_ARTICLE_RE.search(link.text)
                    if m and art and m.group(1) in targets_by_link:
                        number = re.sub(r"\s+", "", art.group(1))
                        edges.setdefault((targets_by_link[m.group(1)], f"art-{number}"), None)
            self_key = (own, unit.unit_id) if own else None
            kept = [e for e in edges if e != self_key and e[1] in known.get(e[0], set())]
            if kept:
                graph[f"{doc.doc_id}:{unit.unit_id}"] = kept
    return graph


def save_graph(graph: Mapping[str, Sequence[UnitKey]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "units": len(graph),
        "edges": sum(len(v) for v in graph.values()),
        "graph": {k: [list(e) for e in v] for k, v in sorted(graph.items())},
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def load_graph(path: Path) -> dict[str, list[UnitKey]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: [(a, u) for a, u in v] for k, v in data["graph"].items()}


# --- expansion -------------------------------------------------------------------------------


@dataclass
class GraphExpander:
    graph: dict[str, list[UnitKey]]
    acts: dict[str, Act]
    cfg: ExpansionConfig

    def __post_init__(self) -> None:
        self._act_of = {d: act for act, spec in self.acts.items() for d in spec.doc_ids}

    @classmethod
    def from_config(cls, cfg: ExpansionConfig, acts_config: Path) -> "GraphExpander":
        if not cfg.graph_path.exists():
            raise FileNotFoundError(
                f"{cfg.graph_path} not found: build it with "
                "`python -m mifid_compass.retrieval.graph`"
            )
        return cls(load_graph(cfg.graph_path), load_acts(acts_config), cfg)

    def _allowed(self, layer: str) -> bool:
        return self.cfg.target_layers is None or layer in self.cfg.target_layers

    def _key(self, hit: Hit) -> UnitKey:
        return self._act_of.get(hit.chunk.doc_id, hit.chunk.doc_id), hit.chunk.unit_id

    def expand(self, client: QdrantClient, collection: str, hits: Sequence[Hit]) -> list[Hit]:
        units: list[list[Hit]] = []
        index: dict[UnitKey, int] = {}
        for h in hits:
            key = self._key(h)
            if key not in index:
                index[key] = len(units)
                units.append([])
            units[index[key]].append(h)
        seeds = units[: self.cfg.seeds]
        n_seeds = len(seeds)
        # with promotion, only the seeds count as present: a cited unit lower in the
        # results is moved up next to them instead of being skipped
        present = {self._key(u[0]) for u in seeds} if self.cfg.promote else set(index)
        added: list[list[Hit]] = []
        moved: set[int] = set()
        for seed in seeds:
            if len(added) >= self.cfg.max_added:
                break
            lang = seed[0].chunk.language
            for act, unit_id in self.graph.get(
                f"{seed[0].chunk.doc_id}:{seed[0].chunk.unit_id}", []
            ):
                if len(added) >= self.cfg.max_added:
                    break
                if (act, unit_id) in present or act not in self.acts:
                    continue
                if (act, unit_id) in index:  # promote: already retrieved, lower down
                    if not self._allowed(units[index[(act, unit_id)]][0].chunk.layer):
                        continue
                    present.add((act, unit_id))
                    moved.add(index[(act, unit_id)])
                    added.append(units[index[(act, unit_id)]])
                    continue
                chunks = fetch_unit_chunks(client, collection, self.acts[act].doc_ids, unit_id)
                if not chunks:
                    continue  # not indexed (other scope, or held out)
                if not self._allowed(chunks[0].layer):
                    continue
                same = [c for c in chunks if c.language == lang] or [
                    c for c in chunks if c.doc_id == chunks[0].doc_id
                ]
                present.add((act, unit_id))
                added.append([
                    Hit(chunk=c, score=0.0, extra={"expanded_from": seed[0].chunk.chunk_id})
                    for c in same[: self.cfg.chunks_per_unit]
                ])  # fmt: skip
        rest = [u for i, u in enumerate(units) if i >= n_seeds and i not in moved]
        if self.cfg.insert is InsertAt.AFTER_SEEDS:
            ordered = seeds + added + rest
        else:
            ordered = seeds + rest + added
        return [h for unit in ordered for h in unit]


# --- CLI -------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the cross-reference graph.")
    parser.add_argument("--acts-config", type=Path, default=Path("configs/eval.yaml"))
    parser.add_argument("--out", type=Path, default=ExpansionConfig().graph_path)
    args = parser.parse_args(argv)
    settings = get_settings()
    docs = [
        LegalDocument.model_validate_json(p.read_text(encoding="utf-8"))
        for p in sorted(settings.processed_dir.glob("*.json"))
    ]
    if not docs:
        print("no parsed documents: run ingest.parse first", file=sys.stderr)
        return 1
    graph = build_graph(docs, load_acts(args.acts_config))
    save_graph(graph, args.out)
    print(f"{args.out}: {len(graph)} units with references, "
          f"{sum(len(v) for v in graph.values())} edges")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
