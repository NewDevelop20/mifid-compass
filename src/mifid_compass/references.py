"""Extract legal citations ("Article 25(2) of MiFID II", "art. 209 de la LMVSI") from text.

A citation is an article head ("Article(s)", "Art.", "artículo(s)", "art.") followed by a
list of article specs and, optionally, the act they belong to:

- specs: ``25``, ``25(2)``, ``25(2)(a)``, ``4(1)(41)`` (EN) or ``25.2``, ``120.2.a)``,
  ``12.i.`` (ES); lists with ``,`` / ``and`` / ``y`` / ``or`` / ``o``; ranges ``40 to 43``
  / ``54 a 56`` (expanded, at most `MAX_RANGE` articles); paragraph lists ``Article 24,
  paragraphs (7), (8) and (9)`` or ``Article 24(1), (2) and (3)``; recitals listed with
  articles ``Article 50(5) and Recital 75 of ...`` (-> ``rec-75``).
- act: an alias from the ``acts`` block of configs/eval.yaml, searched right after
  ``of/in/under (the)`` or ``de (la/los)/del`` - or directly after the article list
  ("Article 60 MiFID II Delegated Regulation", ESMA's "Article 62(1) the MiFID II ...").
  The longest alias wins, it must end on a word boundary, and the act applies to every
  spec of the list.
- safeguard: an alias followed by the number of *another* act ("Delegated Regulation
  (EU) 2017/576" = RTS 28, "MiFID I") does not resolve: the citation is unresolved.

Citations without an act, or naming an act outside the corpus ("of RTS 28",
"del RD 813/2023", "of the UCITS Directive"), are returned as unresolved strings.
Citations without an act that repeat an article already cited with an act in the same
text are not reported again ("Article 24(1) of MiFID II … Article 24(1) requires").

Inside a legal act, a bare "Article 25" or "Article 25 of this Directive" refers to the act
itself: ``extract(text, default_act=...)`` resolves those to it (used by the reference
graph). Shared by retrieval (direct lookup of cited provisions, reference graph) and eval
(golden-set labels); the acts and their aliases live in the `acts` block of
configs/eval.yaml (`load_acts`).
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class Act(BaseModel):
    """One legal act: its language versions (doc_ids) and the names used to cite it."""

    doc_ids: list[str] = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)


def load_acts(path: Path) -> dict[str, Act]:
    """The `acts` block of a YAML file (configs/eval.yaml)."""
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {name: Act.model_validate(spec) for name, spec in (data.get("acts") or {}).items()}


MAX_RANGE = 10

_HEAD_RE = re.compile(r"\b(?:[Aa]rticles?|[Aa]rts?\.|[Aa]rt[ií]culos?)\s+(?=\d)")
# recitals and annexes cited on their own: "Recital 78 of the ...", "Annex II of MiFID II"
_OTHER_HEAD_RE = re.compile(
    r"\b(?:(?P<rec>[Rr]ecitals?|[Cc]onsiderandos?)\s+(?P<rnum>\d{1,3})"
    r"|(?P<annex>Annex|Anexo)\s+(?P<anum>[IVX]{1,5})\b)"
)
# one article spec: number + EN "(2)(a)" or ES ".2.a)" / ".i." paragraph path
_SPEC_RE = re.compile(
    r"(?P<num>\d{1,3}[a-z]?)(?![\d/])"
    r"(?P<paras>(?:\(\s*[0-9a-z]{1,4}\s*\))+"
    r"|(?:\.(?:\d{1,3}|[a-z](?=[.)]))(?:\.[a-z]\)?|[a-z]\))?)+)?"
)
_SEP_RE = re.compile(r"\s*(?:,\s*(?:and|or|y|e|o)?|\s(?:and|or|y|e|o))\s+")
_RANGE_RE = re.compile(r"\s+(?:to|a)\s+(?=\d)")
_PARAS_LIST_RE = re.compile(
    r",?\s*(?:paragraphs?|apartados?)\s+"
    r"(?P<list>\(?\d{1,3}\)?(?:\s*(?:,|and|y)\s*\(?\d{1,3}\)?)*)"
)
_PAREN_ITEM_RE = re.compile(r"\(\s*([0-9a-z]{1,4})\s*\)")
_RECITAL_ITEM_RE = re.compile(r"(?:Recitals?|[Cc]onsiderandos?)\s+(\d{1,3})")
_CONNECTOR_RE = re.compile(
    r"[.,]?\s+(?:of|in|under)\s+(?:the\s+)?|[.,]?\s+(?:de\s+(?:la\s+|los\s+)?|del\s+)"
)
_DIRECT_RE = re.compile(r"\s+(?:the\s+)?")
_FOREIGN_NUMBER_RE = re.compile(
    r"^\s*(?:\((?:EU|UE|EC|CE)\)\s*)?(?:No\.?\s*|n\.?\s*º\s*)?(\d{1,4})\s*/\s*(\d{1,4})"
)
_ROMAN_ONE_RE = re.compile(r"^\s+I\b(?!I)")
# the act citing itself: "of this Directive", "of this Regulation", "de la presente Directiva"
_SELF_RE = re.compile(
    r"(?:this|these)\s+(?:Directive|Regulation|Delegated\s+Regulation|Law|Act)\b"
    r"|(?:(?:la|el)\s+)?(?:presente|esta|este)\s+(?:Directiva|Reglamento|[Ll]ey)\b"
)
# name of an act outside the corpus: capitalised words / numbers and the connectors
# between them ("RTS 28", "UCITS Directive", "RD 813/2023", "Regulation (EU) No 583/2010")
_CONNECTOR_WORDS = {"de", "del", "la", "of", "on", "the", "and", "y", "en"}
_ACT_WORD_RE = re.compile(r"\(?[A-ZÁÉÍÓÚÑ0-9][\w/.\-()º]*|" + "|".join(_CONNECTOR_WORDS))


@dataclass(frozen=True)
class Reference:
    act: str
    unit_id: str  # "art-25", "rec-75"
    paragraph: str | None  # "2", "2.a", "1.41"
    citation: str  # the cited text, for traceability


@dataclass
class Extraction:
    resolved: list[Reference] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Spec:
    number: str
    paragraph: str | None
    recital: bool = False

    @property
    def unit_id(self) -> str:
        return f"rec-{self.number}" if self.recital else f"art-{self.number}"


def _paragraph(raw: str | None) -> str | None:
    """'(2)(a)' -> '2.a', '.2.a)' -> '2.a', '(1)(41)' -> '1.41'."""
    if not raw:
        return None
    parts = re.findall(r"[0-9a-z]+", raw.replace(" ", ""))
    return ".".join(parts) or None


def _act_name(text: str, pos: int) -> str:
    """Leading act-like words at `pos`, without trailing connectors."""
    words: list[str] = []
    for token in text[pos:].split()[:8]:
        word = token.rstrip(".,;:?!")
        if not _ACT_WORD_RE.fullmatch(word):
            break
        words.append(word)
        if word != token:  # punctuation ends the name
            break
    while words and words[-1] in _CONNECTOR_WORDS:
        words.pop()
    name = " ".join(words)
    return name[:-1] if name.endswith(")") and name.count("(") < name.count(")") else name


class ReferenceExtractor:
    def __init__(self, acts: Mapping[str, Act]) -> None:
        # longest alias first, so "MiFID II Delegated Regulation" beats "MiFID II"
        self._aliases = sorted(
            ((alias, act) for act, spec in acts.items() for alias in spec.aliases),
            key=lambda t: -len(t[0]),
        )
        self._numbers: dict[str, set[tuple[str, str]]] = {}
        for act, spec in acts.items():
            pairs: set[tuple[str, str]] = set()
            for alias in spec.aliases:
                for a, b in re.findall(r"(\d+)\s*/\s*(\d+)", alias):
                    pairs |= {(a, b), (b, a)}
            self._numbers[act] = pairs

    # --- parsing --------------------------------------------------------------------------

    def _specs(self, text: str, pos: int) -> tuple[list[_Spec], int]:
        """Parse the article list starting at `pos`; return the specs and the end offset."""
        specs: list[_Spec] = []
        while True:
            m = _SPEC_RE.match(text, pos)
            if not m:
                break
            specs.append(_Spec(m.group("num"), _paragraph(m.group("paras"))))
            pos = m.end()
            if r := _RANGE_RE.match(text, pos):
                end = _SPEC_RE.match(text, r.end())
                if end and m.group("num").isdigit() and end.group("num").isdigit():
                    lo, hi = int(m.group("num")), int(end.group("num"))
                    if 0 < hi - lo <= MAX_RANGE:
                        specs.extend(_Spec(str(n), None) for n in range(lo + 1, hi + 1))
                    else:  # too long (or reversed) to expand: keep both ends
                        specs.append(_Spec(end.group("num"), _paragraph(end.group("paras"))))
                    pos = end.end()
            if p := _PARAS_LIST_RE.match(text, pos):
                base = specs.pop()
                for para in re.findall(r"\d{1,3}", p.group("list")):
                    specs.append(_Spec(base.number, para))
                pos = p.end()
            # paragraph-only items of the same article: "Article 24(1), (2) and (3)"
            while (s := _SEP_RE.match(text, pos)) and (pm := _PAREN_ITEM_RE.match(text, s.end())):
                specs.append(_Spec(specs[-1].number, pm.group(1)))
                pos = pm.end()
            # recitals in the same list: "Article 50(5) and Recital 75 of the ..."
            while (s := _SEP_RE.match(text, pos)) and (rm := _RECITAL_ITEM_RE.match(text, s.end())):
                specs.append(_Spec(rm.group(1), None, recital=True))
                pos = rm.end()
            if (s := _SEP_RE.match(text, pos)) and _SPEC_RE.match(text, s.end()):
                pos = s.end()
                continue
            break
        return specs, pos

    def _alias_at(self, text: str, pos: int) -> tuple[str, str, int] | None:
        """(alias, act, end) of the longest alias starting at `pos`, on a word boundary."""
        for alias, act in self._aliases:
            if text.startswith(alias, pos):
                end = pos + len(alias)
                if end < len(text) and (text[end].isalnum() or text[end] == "_"):
                    continue
                return alias, act, end
        return None

    def _foreign(self, act: str, alias: str, text: str, end: int) -> bool:
        """The alias is followed by another act's number ("(EU) 2017/576", "MiFID I")."""
        if _ROMAN_ONE_RE.match(text[end:]):
            return True
        m = _FOREIGN_NUMBER_RE.match(text[end:])
        if not m:
            return False
        if re.search(r"\d+\s*/\s*\d+", alias):
            return True  # the alias already carries its number: a second one is another act
        return (m.group(1), m.group(2)) not in self._numbers.get(act, set())

    def _find_act(
        self, text: str, pos: int
    ) -> tuple[tuple[str, str, int] | None, re.Match[str] | None]:
        """Alias after a connector ("of the", "del") or directly after the list."""
        conn = _CONNECTOR_RE.match(text, pos)
        if conn and (hit := self._alias_at(text, conn.end())):
            return hit, conn
        direct = _DIRECT_RE.match(text, pos)
        if direct and (hit := self._alias_at(text, direct.end())):
            return hit, conn
        return None, conn

    def _other_heads(self, text: str, out: Extraction) -> None:
        """Recitals and annexes with an act; without one they are not reported (too common)."""
        for head in _OTHER_HEAD_RE.finditer(text):
            unit_id = (
                f"rec-{head.group('rnum')}"
                if head.group("rec")
                else f"annex-{head.group('anum').lower()}"
            )
            act_hit, conn = self._find_act(text, head.end())
            if act_hit is not None:
                alias, act, end = act_hit
                if self._foreign(act, alias, text, end):
                    out.unresolved.append(text[head.start() : end].strip())
                else:
                    out.resolved.append(Reference(act, unit_id, None, text[head.start() : end]))
            elif conn is not None and (name := _act_name(text, conn.end())):
                out.unresolved.append(f"{text[head.start() : conn.end()]}{name}".strip())

    # --- public API -----------------------------------------------------------------------

    def extract(self, text: str, default_act: str | None = None) -> Extraction:
        """Citations of `text`; with `default_act`, bare and "this Directive" citations
        resolve to that act (the text belongs to it)."""
        out = Extraction()
        bare: list[tuple[str, str]] = []  # (article number, citation) without an act
        named: set[str] = set()  # article numbers cited with an act outside the corpus
        for head in _HEAD_RE.finditer(text):
            specs, pos = self._specs(text, head.end())
            if not specs:
                continue
            start = head.start()
            act_hit, conn = self._find_act(text, pos)
            if act_hit is not None:
                alias, act, end = act_hit
                if self._foreign(act, alias, text, end):
                    tail = _FOREIGN_NUMBER_RE.match(text[end:]) or _ROMAN_ONE_RE.match(text[end:])
                    out.unresolved.append(text[start : end + (tail.end() if tail else 0)].strip())
                    named.update(s.number for s in specs if not s.recital)
                    continue
                citation = text[start:end]
                for s in specs:
                    out.resolved.append(Reference(act, s.unit_id, s.paragraph, citation))
                continue
            if default_act is not None and (
                (conn is not None and _SELF_RE.match(text, conn.end())) or conn is None
            ):
                for s in specs:
                    out.resolved.append(Reference(default_act, s.unit_id, s.paragraph,
                                                  text[start:pos].strip()))  # fmt: skip
                continue
            if conn is not None:  # names an act, but not one of the corpus
                name = _act_name(text, conn.end())
                out.unresolved.append(f"{text[start:pos]}{text[pos : conn.end()]}{name}".strip())
                named.update(s.number for s in specs if not s.recital)
                continue
            for s in specs:
                if not s.recital:
                    bare.append((s.number, text[start:pos].strip().rstrip(".")))

        self._other_heads(text, out)

        # a bare citation repeating an article already cited with an act is not reported
        cited = {r.unit_id.removeprefix("art-") for r in out.resolved} | named
        for number, citation in bare:
            if number not in cited and citation not in out.unresolved:
                out.unresolved.append(citation)
        unique: dict[tuple[str, str, str | None], Reference] = {}
        for r in out.resolved:  # first citation wins for each (act, unit, paragraph)
            unique.setdefault((r.act, r.unit_id, r.paragraph), r)
        out.resolved = list(unique.values())
        return out
