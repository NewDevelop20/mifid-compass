"""Check the golden-set labels against the consolidated versions of the EU acts.

The labels were written against the original OJ texts (Phase 3). For every act whose
manifest entry has `recitals_from` (i.e. a consolidated text plus its original), each
distinct (act, unit_id, paragraph) label is looked up in both versions and reported when:

- MISSING            the unit is not in the consolidated text (deleted article)
- PARAGRAPH-MISSING  the unit exists but the labelled paragraph does not
- CHANGED            the text differs significantly (word similarity below the threshold)

One line per label, with the golden items that use it, so a person decides what to do.

    uv run python -m mifid_compass.eval.validate_labels [--threshold 0.85]
"""

import argparse
import difflib
import re
import sys
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from mifid_compass.eval.config import load_eval_config
from mifid_compass.eval.golden import load_golden
from mifid_compass.eval.schema import GoldenSet
from mifid_compass.ingest.manifest import load_manifest
from mifid_compass.ingest.md_eurlex import parse_eurlex_md
from mifid_compass.ingest.schema import LegalDocument, LegalUnit

DEFAULT_THRESHOLD = 0.85


@dataclass(frozen=True)
class Versions:
    original: LegalDocument
    consolidated: LegalDocument


@dataclass
class Finding:
    status: str  # MISSING | PARAGRAPH-MISSING | CHANGED
    label: str  # "mifid2:art-27(3)"
    detail: str
    items: list[str] = field(default_factory=list)

    def line(self) -> str:
        used = ", ".join(self.items)
        return (
            f"{self.status:<17} {self.label:<28} {self.detail} — {len(self.items)} item(s): {used}"
        )


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _words(a), _words(b), autojunk=False).ratio()


def _in_paragraph(ref: str | None, paragraph: str | None) -> bool:
    if paragraph is None:
        return True
    return ref is not None and (ref == paragraph or ref.startswith(paragraph + "."))


def _text(unit: LegalUnit, paragraph: str | None) -> str:
    return " ".join(p.text for p in unit.paragraphs if _in_paragraph(p.ref, paragraph))


def _count(unit: LegalUnit, paragraph: str | None) -> int:
    return sum(_in_paragraph(p.ref, paragraph) for p in unit.paragraphs)


def compare_label(
    versions: Versions, unit_id: str, paragraph: str | None, threshold: float
) -> tuple[str, str] | None:
    """(status, detail) when the label needs a decision, None when it still holds."""
    new = next((u for u in versions.consolidated.units if u.unit_id == unit_id), None)
    old = next((u for u in versions.original.units if u.unit_id == unit_id), None)
    if new is None:
        title = f" ('{old.title}')" if old is not None and old.title else ""
        return "MISSING", f"unit not in the consolidated text{title}; deleted"
    notes = [n for n in new.amendment_notes if paragraph is None or paragraph in n]
    note = f"; notes: {'; '.join(notes)}" if notes else ""
    if paragraph is not None and _count(new, paragraph) == 0:
        return "PARAGRAPH-MISSING", f"paragraph {paragraph} not in the consolidated text{note}"
    if old is None:
        return None  # not in the original (inserted article): nothing to compare
    before, after = _text(old, paragraph), _text(new, paragraph)
    ratio = similarity(before, after)
    if ratio >= threshold:
        return None
    parts = [f"similarity {ratio:.3f}"]
    n_old, n_new = _count(old, paragraph), _count(new, paragraph)
    if n_old != n_new:
        parts.append(f"paragraphs {n_old}→{n_new}")
    words_old, words_new = len(_words(before)), len(_words(after))
    parts.append(f"words {words_old}→{words_new}")
    if _words(old.title or "") != _words(new.title or ""):
        parts.append(f"title '{old.title}' → '{new.title}'")
    return "CHANGED", "; ".join(parts) + note


def validate(
    golden: GoldenSet, versions: Mapping[str, Versions], threshold: float = DEFAULT_THRESHOLD
) -> list[Finding]:
    """Findings for the labels of the acts in `versions`, in label order."""
    uses: dict[tuple[str, str, str | None], list[str]] = defaultdict(list)
    for item in golden.items:
        for rel in item.relevant:
            if rel.act in versions:
                key = (rel.act, rel.unit_id, rel.paragraph)
                if item.id not in uses[key]:
                    uses[key].append(item.id)
    findings: list[Finding] = []
    for (act, unit_id, paragraph), items in uses.items():
        result = compare_label(versions[act], unit_id, paragraph, threshold)
        if result is not None:
            label = f"{act}:{unit_id}" + (f"({paragraph})" if paragraph else "")
            findings.append(Finding(result[0], label, result[1], items))
    order = {"MISSING": 0, "PARAGRAPH-MISSING": 1, "CHANGED": 2}
    findings.sort(key=lambda f: (order[f.status], f.label))
    return findings


def load_versions(manifest_path: Path, eval_config: Path, root: Path) -> dict[str, Versions]:
    """act -> (original, consolidated) for the acts with a consolidated text.

    Each act is compared in the language of its first doc_id (the labels are per act).
    """
    manifest = load_manifest(manifest_path)
    cfg = load_eval_config(eval_config)
    out: dict[str, Versions] = {}
    for act, spec in cfg.acts.items():
        src = manifest.get(spec.doc_ids[0])
        if src.recitals_from is None or src.local_path is None:
            continue
        original_md = (root / src.recitals_from).read_text(encoding="utf-8")
        consolidated_md = (root / src.local_path).read_text(encoding="utf-8")
        args = (src.id, src.title, src.layer, src.language)
        out[act] = Versions(
            original=parse_eurlex_md(original_md, *args),
            consolidated=parse_eurlex_md(consolidated_md, *args, recitals_md=original_md),
        )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--config", type=Path, default=Path("configs/eval.yaml"))
    parser.add_argument("--manifest", type=Path, default=Path("data/manifest.yaml"))
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    args = parser.parse_args(argv)

    cfg = load_eval_config(args.config)
    golden = load_golden(Path(cfg.golden_path))
    if golden is None:
        print(f"no golden set at {cfg.golden_path}", file=sys.stderr)
        return 1
    versions = load_versions(args.manifest, args.config, Path("."))
    findings = validate(golden, versions, args.threshold)
    labels = {
        (r.act, r.unit_id, r.paragraph)
        for i in golden.items
        for r in i.relevant
        if r.act in versions
    }
    for f in findings:
        print(f.line())
    print(
        f"\n{len(findings)} of {len(labels)} labels on consolidated acts "
        f"({', '.join(sorted(versions))}) need a decision (threshold {args.threshold})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
