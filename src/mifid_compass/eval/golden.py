"""Draft the golden set from the held-out Q&As, with automatic legal-reference labels.

For every held-out Q&A (eval/golden/holdout.yaml) a `GoldenItem` is created:

- ``id`` = ``"<doc_id>:<unit_id>"``, ``question`` = the Q&A question, ``reference_answer``
  = the official answer;
- ``relevant`` = the legal provisions cited in the question and the answer
  (`mifid_compass.references`), each validated against the parsed documents of its act - a cited
  article missing from the corpus (e.g. added by a later amendment) goes to
  ``unresolved_refs`` instead;
- case-specific ``reference_overrides`` from configs/eval.yaml resolve the few citations
  that name no act (labelled ``source: manual``).

Merge: if golden.yaml exists, items with ``reviewed: true`` are kept exactly as they are;
the others are regenerated. The YAML uses block scalars for long texts, so it can be
reviewed and edited by hand.

Usage:
    uv run python -m mifid_compass.eval.golden [--config configs/eval.yaml]
"""

import argparse
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml

from mifid_compass.config import get_settings
from mifid_compass.eval.config import EvalConfig, ReferenceOverride, load_eval_config
from mifid_compass.eval.holdout import load_holdout
from mifid_compass.eval.schema import (
    GoldenItem,
    GoldenSet,
    Holdout,
    OutOfScopeSet,
    RelevantUnit,
)
from mifid_compass.ingest.schema import LegalDocument, LegalUnit
from mifid_compass.references import ReferenceExtractor

# --- building ---------------------------------------------------------------------------------


def act_units(cfg: EvalConfig, docs: Mapping[str, LegalDocument]) -> dict[str, set[str]]:
    """act -> unit_ids present in any parsed language version of the act."""
    out: dict[str, set[str]] = {}
    for act, spec in cfg.acts.items():
        out[act] = {u.unit_id for d in spec.doc_ids if d in docs for u in docs[d].units}
    return out


def qa_text(unit: LegalUnit) -> tuple[str, str]:
    """Question and official answer of a parsed Q&A."""
    question = (unit.title or unit.heading).strip()
    return question, "\n\n".join(p.text.strip() for p in unit.paragraphs)


def _item(
    doc: LegalDocument,
    unit: LegalUnit,
    extractor: ReferenceExtractor,
    valid: Mapping[str, set[str]],
) -> GoldenItem:
    question, answer = qa_text(unit)
    relevant: list[RelevantUnit] = []
    unresolved: list[str] = []
    seen: set[tuple[str, str, str | None]] = set()
    # one pass over question + answer: a bare "Article 62(2)" in the answer is recognised as
    # a repetition of "Article 62(2) of the MiFID II Delegated Regulation" in the question
    for text in (f"{question}\n\n{answer}",):
        found = extractor.extract(text)
        for ref in found.resolved:
            key = (ref.act, ref.unit_id, ref.paragraph)
            if key in seen:
                continue
            seen.add(key)
            if ref.unit_id in valid.get(ref.act, set()):
                relevant.append(
                    RelevantUnit(act=ref.act, unit_id=ref.unit_id, paragraph=ref.paragraph)
                )
            else:
                unresolved.append(f"{ref.citation} [{ref.act}:{ref.unit_id} not in corpus]")
        unresolved.extend(u for u in found.unresolved if u not in unresolved)
    return GoldenItem(
        id=f"{doc.doc_id}:{unit.unit_id}",
        question=question,
        question_lang=doc.language,
        reference_answer=answer,
        source_doc=doc.doc_id,
        source_unit=unit.unit_id,
        section=(unit.number or unit.unit_id.removeprefix("q-")).split(".", 1)[0],
        relevant=relevant,
        unresolved_refs=unresolved,
    )


def apply_overrides(
    items: list[GoldenItem],
    overrides: Iterable[ReferenceOverride],
    valid: Mapping[str, set[str]],
) -> list[ReferenceOverride]:
    """Resolve the overridden citations in place; return the overrides that matched nothing."""
    by_id = {i.id: i for i in items}
    unused = []
    for ov in overrides:
        item = by_id.get(ov.item)
        if item is None or ov.citation not in item.unresolved_refs:
            unused.append(ov)
            continue
        item.unresolved_refs.remove(ov.citation)
        for t in ov.resolve_to:
            if t.unit_id not in valid.get(t.act, set()):
                item.unresolved_refs.append(f"{ov.citation} [{t.act}:{t.unit_id} not in corpus]")
                continue
            ref = RelevantUnit(act=t.act, unit_id=t.unit_id, paragraph=t.paragraph, source="manual")
            key = (ref.act, ref.unit_id, ref.paragraph)
            if all((r.act, r.unit_id, r.paragraph) != key for r in item.relevant):
                item.relevant.append(ref)
    return unused


def build_golden(
    cfg: EvalConfig, holdout: Holdout, docs: Mapping[str, LegalDocument]
) -> tuple[GoldenSet, list[ReferenceOverride]]:
    extractor = ReferenceExtractor(cfg.acts)
    valid = act_units(cfg, docs)
    items: list[GoldenItem] = []
    for doc_id, unit_ids in holdout.units.items():
        if doc_id not in docs:
            raise ValueError(f"{doc_id} is in the holdout but not parsed")
        units = {u.unit_id: u for u in docs[doc_id].units}
        missing = [u for u in unit_ids if u not in units]
        if missing:
            raise ValueError(
                f"{doc_id}: held-out units not found in the parsed document: {missing}"
            )
        items.extend(_item(docs[doc_id], units[u], extractor, valid) for u in unit_ids)
    unused = apply_overrides(items, cfg.reference_overrides, valid)
    return GoldenSet(seed=holdout.seed, items=items), unused


def merge(existing: GoldenSet | None, generated: GoldenSet) -> tuple[GoldenSet, list[str]]:
    """Keep reviewed items verbatim, regenerate the rest. Returns the set and kept-orphan ids."""
    if existing is None:
        return generated, []
    reviewed = {i.id: i for i in existing.items if i.reviewed}
    items = [reviewed.pop(i.id, i) for i in generated.items]
    orphans = list(reviewed)  # reviewed items no longer in the holdout: kept, but reported
    items.extend(reviewed.values())
    return GoldenSet(seed=generated.seed, items=items), orphans


# --- YAML i/o ---------------------------------------------------------------------------------


class _BlockDumper(yaml.SafeDumper):
    """Long or multi-line strings as `|` block scalars (readable, hand-editable diffs)."""


def _str(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    if "\n" in value or len(value) > 80:
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", value)


_BlockDumper.add_representer(str, _str)


def clean(value: Any) -> Any:
    """Strip trailing spaces on every line (block scalars cannot hold them)."""
    if isinstance(value, str):
        return "\n".join(line.rstrip() for line in value.split("\n"))
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    return value


def write_golden(golden: GoldenSet, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# Golden set draft - generated by `python -m mifid_compass.eval.golden`.\n"
        "# Review an item, fix `relevant` / `unresolved_refs` if needed and set `reviewed: true`:\n"
        "# reviewed items are never overwritten when the draft is regenerated.\n"
    )
    data = clean(golden.model_dump(mode="json"))
    for item in data["items"]:
        if item["text_sha256"] is None:
            del item["text_sha256"]
    body = yaml.dump(data, Dumper=_BlockDumper, sort_keys=False, allow_unicode=True, width=100)
    path.write_text(header + body, encoding="utf-8")


def load_out_of_scope(path: Path) -> OutOfScopeSet:
    """Questions the system must refuse (abstention); validated with OutOfScopeItem."""
    with path.open(encoding="utf-8") as f:
        return OutOfScopeSet.model_validate(yaml.safe_load(f))


def load_golden(path: Path) -> GoldenSet | None:
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as f:
        return GoldenSet.model_validate(yaml.safe_load(f))


# --- reporting --------------------------------------------------------------------------------


def _act_of_unresolved(ref: str) -> str:
    """Group key for an unresolved citation: the act named, or '(no act)'."""
    if "[" in ref:
        return "(article not in corpus)"
    for sep in (" of the ", " of ", " del ", " de la ", " de los ", " de ", " in "):
        if sep in ref:
            name = ref.split(sep, 1)[1].strip()
            return name if name[:1].isupper() or name[:1].isdigit() else "(unnamed act)"
    return "(no act)"


def stats(golden: GoldenSet, top: int = 10) -> list[str]:
    items = golden.items
    without = [i.id for i in items if not i.relevant]
    by_source = Counter(i.source_doc for i in items)
    unresolved = Counter(_act_of_unresolved(r) for i in items for r in i.unresolved_refs)
    n_refs = sum(len(i.relevant) for i in items)
    lines = [
        f"items: {len(items)} ({', '.join(f'{k}: {v}' for k, v in by_source.items())}); "
        f"reviewed: {sum(i.reviewed for i in items)}",
        f"relevant references: {n_refs} ({n_refs / max(len(items), 1):.1f} per item); "
        f"manual: {sum(r.source == 'manual' for i in items for r in i.relevant)}",
        f"items without any relevant reference: {len(without)}",
        f"unresolved citations: {sum(unresolved.values())}; most frequent:",
    ]
    lines += [f"    {n:3d}  {name}" for name, n in unresolved.most_common(top)]
    return lines


# --- CLI --------------------------------------------------------------------------------------


def load_docs(processed_dir: Path, doc_ids: Iterable[str]) -> dict[str, LegalDocument]:
    docs = {}
    for doc_id in doc_ids:
        path = processed_dir / f"{doc_id}.json"
        if path.exists():
            docs[doc_id] = LegalDocument.model_validate_json(path.read_text(encoding="utf-8"))
    return docs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Draft the golden set from held-out Q&As.")
    parser.add_argument("--config", type=Path, default=None, help="default: configs/eval.yaml")
    parser.add_argument("--processed-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    settings = get_settings()
    cfg = load_eval_config(args.config or settings.eval_config_path)
    holdout = load_holdout(cfg.holdout_path)
    if holdout is None:
        print(f"no holdout split at {cfg.holdout_path}: run `python -m mifid_compass.eval.split`")
        return 1
    act_docs = [d for spec in cfg.acts.values() for d in spec.doc_ids]
    docs = load_docs(args.processed_dir or settings.processed_dir, [*holdout.units, *act_docs])
    missing_acts = [d for d in act_docs if d not in docs]
    if missing_acts:
        print(
            f"warning: act documents not parsed, their articles cannot be validated: {missing_acts}"
        )

    generated, unused = build_golden(cfg, holdout, docs)
    golden, orphans = merge(load_golden(cfg.golden_path), generated)
    write_golden(golden, cfg.golden_path)
    for line in stats(golden):
        print(line)
    for ov in unused:
        print(
            f"warning: override did not match any unresolved citation: {ov.item} / {ov.citation!r}"
        )
    for item_id in orphans:
        print(f"warning: reviewed item no longer in the holdout (kept): {item_id}")
    print(f"wrote {cfg.golden_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
