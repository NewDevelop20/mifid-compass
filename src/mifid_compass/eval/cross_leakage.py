"""Detect cross leakage: indexed CNMV Q&As that reproduce or point to held-out ESMA Q&As.

ADR 0005: some CNMV answers copy or cite ESMA Q&As (they send the reader to a
Q&A number and the title of its section). If the ESMA Q&A is held out but the CNMV one
is indexed, its answer still reaches the evaluation index. Every
held-out ESMA Q&A is crossed with every indexed CNMV Q&A, with two signals:

a) explicit references in the CNMV text, resolved to ESMA unit ids (`q-<section>.<n>`)
   from the ESMA section named next to the number; without one the reference is
   "ambiguous" and matched to every held-out Q&A with that number;
b) bge-m3 dense similarity (multilingual: catches translations), of the whole Q&As and of
   their most similar pair of paragraphs (a CNMV answer may copy one ESMA paragraph).

The output is a list of candidates for manual review; nothing is excluded automatically.

    HF_HUB_OFFLINE=1 uv run python -m mifid_compass.eval.cross_leakage
"""

import argparse
import logging
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from mifid_compass.config import get_settings
from mifid_compass.eval.config import CrossLeakage, load_eval_config
from mifid_compass.eval.holdout import load_holdout
from mifid_compass.eval.schema import Holdout
from mifid_compass.index.embedder import BGEM3Embedder, Embedder, HashingEmbedder
from mifid_compass.ingest.schema import LegalDocument, LegalUnit

log = logging.getLogger(__name__)

# --- a) explicit references ------------------------------------------------------------------

# Section of ESMA35-43-349 named in a Spanish or English reference. The match closest
# after the number wins (then the closest before it); on a tie, the longer one
# ("Inducements (research)" is section 7, "Inducements" alone section 12).
SECTION_KEYWORDS: dict[int, str] = {
    1: r"best execution|mejor ejecuci[oó]n",
    2: r"suitability|idoneidad",
    3: r"recording of telephone|grabaci[oó]n",
    5: r"independent basis|asesoramiento independiente",
    6: r"underwriting|aseguramiento|colocaci[oó]n",
    7: r"inducements \(research\)|\bresearch\b",
    8: r"post-sale|informaci[oó]n ex post",
    9: r"costs and charges|costes y gastos|informaci[oó]n (?:de|sobre) costes|\bcostes\b",
    10: r"complex financial|conveniencia|instrumentos financieros complejos",
    11: r"client categori[sz]ation|clasificaci[oó]n de clientes",
    12: r"\binducements\b|\bincentivos\b",
    13: r"third[- ]country|terceros pa[ií]ses",
    15: r"other issues|otras cuestiones",
    16: r"product governance|gobernanza de productos?",
    17: r"product intervention|intervenci[oó]n de productos?",
    18: r"\bBRRD\b|resoluci[oó]n",
}
_SECTION_RES = {s: re.compile(p, re.IGNORECASE) for s, p in SECTION_KEYWORDS.items()}
_EXPLICIT_SECTION_RE = re.compile(r"\bsecci[oó]n\s+(\d{1,2})\b|\bsection\s+(\d{1,2})\b", re.I)

_NUM = r"(\d{1,2}(?:\.\d{1,2})?)(?:\s*\(ESMA_QA_\d+\))?"
# "Q&A 24", "las Q&A de ESMA 1 (ESMA_QA_1789) y 10", "pregunta 21", "preguntas 3.5 y 3.6"
_REF_RE = re.compile(
    r"\b(?:Q&As?|preguntas?|questions?)\b(?:\s+(?:de\s+)?ESMA)?\s+"
    + _NUM
    + r"((?:\s*(?:,|\by\b|\band\b)\s*"
    + _NUM
    + r")*)",
    re.IGNORECASE,
)
_MORE_RE = re.compile(_NUM)
WINDOW = 250  # characters around a reference searched for "ESMA" and the section name


@dataclass(frozen=True)
class Reference:
    target: str  # ESMA unit id, "q-9.24"
    text: str  # excerpt of the CNMV text around the reference
    ambiguous: bool = False  # no section named: matched by number only


def _section_near(text: str, start: int, end: int) -> int | None:
    after, before = text[end : end + WINDOW], text[max(0, start - WINDOW) : start]
    if m := _EXPLICIT_SECTION_RE.search(after):
        return int(m.group(1) or m.group(2))
    for chunk, pick_last in ((after, False), (before, True)):
        best: tuple[int, int, int] | None = None  # (distance, -length, section)
        for section, rx in _SECTION_RES.items():
            matches = list(rx.finditer(chunk))
            if not matches:
                continue
            m = matches[-1] if pick_last else matches[0]
            distance = len(chunk) - m.end() if pick_last else m.start()
            key = (distance, -(m.end() - m.start()), section)
            if best is None or key < best:
                best = key
        if best is not None:
            return best[2]
    return None


def find_references(text: str, numbers_by_section: dict[int, set[int]]) -> list[Reference]:
    """ESMA Q&As cited in `text`; `numbers_by_section` lists the Q&As that exist."""
    refs: list[Reference] = []
    for m in _REF_RE.finditer(text):
        start, end = m.start(), m.end()
        window = text[max(0, start - WINDOW) : end + WINDOW]
        if "ESMA" not in window:
            continue
        excerpt = re.sub(r"\s+", " ", text[max(0, start - 80) : end + 120]).strip()
        numbers = [m.group(1)] + [n.group(1) for n in _MORE_RE.finditer(m.group(2) or "")]
        section = _section_near(text, start, end)
        for number in numbers:
            if "." in number:  # "pregunta 3.5": the section is in the number
                sec, n = (int(x) for x in number.split("."))
                if n in numbers_by_section.get(sec, set()):
                    refs.append(Reference(f"q-{sec}.{n}", excerpt))
                continue
            n = int(number)
            if section is not None and n in numbers_by_section.get(section, set()):
                refs.append(Reference(f"q-{section}.{n}", excerpt))
            elif section is None:
                refs.extend(
                    Reference(f"q-{s}.{n}", excerpt, ambiguous=True)
                    for s, ns in sorted(numbers_by_section.items())
                    if n in ns
                )
    return list(dict.fromkeys(refs))


# --- b) similarity ---------------------------------------------------------------------------


def qa_text(unit: LegalUnit) -> str:
    return " ".join([unit.title or unit.heading, *(p.text for p in unit.paragraphs)])


def _paragraphs(unit: LegalUnit, min_words: int) -> list[str]:
    texts = [unit.title or unit.heading, *(p.text for p in unit.paragraphs)]
    return [t for t in texts if len(t.split()) >= min_words]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


# --- candidates ------------------------------------------------------------------------------


@dataclass
class Candidate:
    target: str  # held-out ESMA unit
    candidate: str  # indexed CNMV unit
    qa_score: float
    paragraph_score: float
    target_excerpt: str
    candidate_excerpt: str
    references: list[Reference] = field(default_factory=list)
    similar: bool = False  # above one of the similarity thresholds

    @property
    def signals(self) -> str:
        out = []
        if any(not r.ambiguous for r in self.references):
            out.append("reference")
        elif self.references:
            out.append("reference?")
        if self.similar:
            out.append("similarity")
        return " + ".join(out)


@dataclass
class Detection:
    candidates: list[Candidate]
    calibration: list[tuple[str, str, float]]  # (target, candidate, Q&A similarity)
    near_misses: list[tuple[str, str, float, float]]  # (target, candidate, Q&A, ¶)


NEAR_MISSES = 15


def _excerpt(text: str, n: int = 200) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _numbers_by_section(units: Iterable[LegalUnit]) -> dict[int, set[int]]:
    out: dict[int, set[int]] = {}
    for u in units:
        if m := re.fullmatch(r"q-(\d+)\.(\d+)", u.unit_id):
            out.setdefault(int(m.group(1)), set()).add(int(m.group(2)))
    return out


def detect(
    target_doc: LegalDocument,
    candidate_doc: LegalDocument,
    holdout: Holdout,
    embedder: Embedder,
    cfg: CrossLeakage,
) -> "Detection":
    """Candidates (held-out target x indexed candidate), calibration pairs, near misses.

    The calibration pairs are every explicit, unambiguous reference of the candidate doc
    (held out or not) with the similarity of the two Q&As: where real copies score.
    """
    held = set(holdout.units.get(target_doc.doc_id, []))
    targets = [u for u in target_doc.units if u.unit_id in held]
    excluded = set(holdout.units.get(candidate_doc.doc_id, []))
    excluded |= set(holdout.excluded_only.get(candidate_doc.doc_id, []))
    indexed = [u for u in candidate_doc.units if u.unit_id not in excluded]
    numbers = _numbers_by_section(target_doc.units)

    # whole Q&As: all of them, for the calibration pairs too
    t_vecs = dict(zip([u.unit_id for u in target_doc.units],
                      [e.dense for e in embedder.embed_documents(
                          [qa_text(u) for u in target_doc.units])], strict=True))  # fmt: skip
    c_vecs = dict(zip([u.unit_id for u in candidate_doc.units],
                      [e.dense for e in embedder.embed_documents(
                          [qa_text(u) for u in candidate_doc.units])], strict=True))  # fmt: skip

    # paragraphs: held-out targets x indexed candidates only
    def paragraph_vectors(units: list[LegalUnit]) -> dict[str, list[tuple[str, list[float]]]]:
        flat = [(u.unit_id, t) for u in units for t in _paragraphs(u, cfg.min_paragraph_words)]
        vecs = embedder.embed_documents([t for _, t in flat]) if flat else []
        out: dict[str, list[tuple[str, list[float]]]] = {u.unit_id: [] for u in units}
        for (uid, text), emb in zip(flat, vecs, strict=True):
            out[uid].append((text, emb.dense))
        return out

    t_pars, c_pars = paragraph_vectors(targets), paragraph_vectors(indexed)

    refs_by_candidate = {
        u.unit_id: find_references(qa_text(u), numbers) for u in candidate_doc.units
    }
    calibration = sorted(
        {
            (r.target, uid, round(cosine(t_vecs[r.target], c_vecs[uid]), 4))
            for uid, refs in refs_by_candidate.items()
            for r in refs
            if not r.ambiguous and r.target in t_vecs
        },
        key=lambda x: -x[2],
    )

    candidates: list[Candidate] = []
    misses: list[tuple[str, str, float, float]] = []
    for t in targets:
        for c in indexed:
            refs = [r for r in refs_by_candidate[c.unit_id] if r.target == t.unit_id]
            qa_score = cosine(t_vecs[t.unit_id], c_vecs[c.unit_id])
            best = (-1.0, qa_text(t), qa_text(c))
            for t_text, t_vec in t_pars[t.unit_id]:
                for c_text, c_vec in c_pars[c.unit_id]:
                    score = cosine(t_vec, c_vec)
                    if score > best[0]:
                        best = (score, t_text, c_text)
            similar = qa_score >= cfg.similarity_threshold or best[0] >= cfg.paragraph_threshold
            if not (refs or similar):
                misses.append((t.unit_id, c.unit_id, qa_score, best[0]))
                continue
            candidate_excerpt = refs[0].text if refs and not similar else best[2]
            candidates.append(Candidate(t.unit_id, c.unit_id, qa_score, best[0],
                                        _excerpt(best[1]), _excerpt(candidate_excerpt),
                                        refs, similar))  # fmt: skip
    candidates.sort(key=lambda c: (-int(any(not r.ambiguous for r in c.references)),
                                   -max(c.qa_score, c.paragraph_score)))  # fmt: skip
    misses.sort(key=lambda m: -max(m[2], m[3]))
    return Detection(candidates, calibration, misses[:NEAR_MISSES])


def render(
    detection: "Detection",
    cfg: CrossLeakage,
    holdout: Holdout,
) -> str:
    candidates, calibration = detection.candidates, detection.calibration
    n_targets = len(holdout.units.get(cfg.target_doc, []))
    lines = [
        "# Cross leakage candidates (ADR 0005)",
        "",
        f"Held-out `{cfg.target_doc}` Q&As ({n_targets}) crossed with the indexed "
        f"`{cfg.candidate_doc}` Q&As. Thresholds: whole Q&A ≥ {cfg.similarity_threshold}, "
        f"best paragraph pair ≥ {cfg.paragraph_threshold} (bge-m3 dense cosine). "
        "Review each pair; confirmed CNMV units go to `excluded_only` in "
        "`eval/golden/holdout.yaml`.",
        "",
        f"**{len(candidates)} candidates.**",
        "",
        "| # | ESMA (held out) | CNMV (indexed) | signals | Q&A sim | best ¶ sim |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for i, c in enumerate(candidates, 1):
        lines.append(f"| {i} | {c.target} | {c.candidate} | {c.signals} | "
                     f"{c.qa_score:.3f} | {c.paragraph_score:.3f} |")  # fmt: skip
    lines.append("")
    for i, c in enumerate(candidates, 1):
        lines += [f"## {i}. {c.target} ↔ {c.candidate} — {c.signals}", ""]
        for r in c.references:
            tag = " (ambiguous: no section named)" if r.ambiguous else ""
            lines.append(f"- Reference{tag}: «{r.text}»")
        lines += [
            f"- ESMA: «{c.target_excerpt}»",
            f"- CNMV: «{c.candidate_excerpt}»",
            "",
        ]
    lines += [
        "## Near misses",
        "",
        f"The {NEAR_MISSES} most similar pairs below both thresholds, to calibrate them.",
        "",
        "| ESMA | CNMV | Q&A sim | best ¶ sim |",
        "| --- | --- | --- | --- |",
        *(f"| {t} | {c} | {q:.3f} | {p:.3f} |" for t, c, q, p in detection.near_misses),
        "",
        "## Calibration: explicit references (held out or not)",
        "",
        "Whole-Q&A similarity of every CNMV Q&A with the ESMA Q&A it cites unambiguously.",
        "",
        "| ESMA | CNMV | Q&A sim | held out |",
        "| --- | --- | --- | --- |",
    ]
    held = set(holdout.units.get(cfg.target_doc, []))
    lines += [f"| {t} | {c} | {s:.3f} | {'yes' if t in held else ''} |" for t, c, s in calibration]
    return "\n".join(lines) + "\n"


def _load(processed: Path, doc_id: str) -> LegalDocument:
    return LegalDocument.model_validate_json((processed / f"{doc_id}.json").read_text("utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List CNMV Q&As that leak held-out ESMA ones.")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--embedder", choices=["bge-m3", "hashing"], default="bge-m3")
    parser.add_argument(
        "--out", type=Path, default=None, help="default: <reports>/cross_leakage_candidates.md"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    settings = get_settings()
    cfg = load_eval_config(args.config or settings.eval_config_path)
    holdout = load_holdout(cfg.holdout_path)
    if holdout is None:
        log.error("no holdout at %s: run eval.split first", cfg.holdout_path)
        return 1
    processed = settings.data_dir / "processed"
    target = _load(processed, cfg.cross_leakage.target_doc)
    candidate = _load(processed, cfg.cross_leakage.candidate_doc)
    embedder: Embedder = (
        HashingEmbedder() if args.embedder == "hashing" else BGEM3Embedder(settings.embedding_model)
    )
    detection = detect(target, candidate, holdout, embedder, cfg.cross_leakage)
    out = args.out or cfg.reports_dir / "cross_leakage_candidates.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(detection, cfg.cross_leakage, holdout), encoding="utf-8")
    log.info("%d candidates -> %s", len(detection.candidates), out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
