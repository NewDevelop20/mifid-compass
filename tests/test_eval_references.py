"""Citation extraction, on the required cases, on real sentences of ESMA35-43-349
(held-out Q&As) and on citations written as in the CNMV MiFID II FAQ."""

from pathlib import Path

import pytest

from mifid_compass.eval.config import load_eval_config
from mifid_compass.references import ReferenceExtractor

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def x() -> ReferenceExtractor:
    return ReferenceExtractor(load_eval_config(ROOT / "configs" / "eval.yaml").acts)


def refs(x: ReferenceExtractor, text: str) -> list[tuple[str, str, str | None]]:
    return [(r.act, r.unit_id, r.paragraph) for r in x.extract(text).resolved]


# --- required cases -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Article 25(2) of MiFID II", [("mifid2", "art-25", "2")]),
        (
            "Articles 24(4), 25(2) and 27 of the MiFID II Delegated Regulation",
            [("dr-2017-565", "art-24", "4"), ("dr-2017-565", "art-25", "2"),
             ("dr-2017-565", "art-27", None)],
        ),
        ("in line with Article 65(6) of the Delegated Regulation", [("dr-2017-565", "art-65", "6")]),
        ("artículo 25.2 de MiFID II", [("mifid2", "art-25", "2")]),
        ("artículos 54 y 55 del Reglamento Delegado",
         [("dr-2017-565", "art-54", None), ("dr-2017-565", "art-55", None)]),
        ("art. 209 de la LMVSI", [("ley-6-2023", "art-209", None)]),
    ],
)  # fmt: skip
def test_required_cases(
    x: ReferenceExtractor, text: str, expected: list[tuple[str, str, str | None]]
) -> None:
    out = x.extract(text)
    assert [(r.act, r.unit_id, r.paragraph) for r in out.resolved] == expected
    assert out.unresolved == []


@pytest.mark.parametrize(
    ("text", "unresolved"),
    [
        ("in accordance with Article 3(3) of RTS 28.", ["Article 3(3) of RTS 28"]),
        ("as required by Article 5 of the UCITS Directive.", ["Article 5 of the UCITS Directive"]),
        ("This is consistent with Article 40(5), which states", ["Article 40(5)"]),
    ],
)
def test_unresolved_cases(x: ReferenceExtractor, text: str, unresolved: list[str]) -> None:
    out = x.extract(text)
    assert out.resolved == [] and out.unresolved == unresolved


# --- real sentences: ESMA35-43-349 ------------------------------------------------------------

ESMA = [
    # q-1.3: the second, bare "Article 24(1)" repeats the first one: not reported
    ("In order to comply with the requirement under Article 24(1) of MiFID II to act in the best "
     "interests of its clients, firms will need to regularly assess the market landscape [...] Also, "
     "in order to comply with the requirement under Article 24(1) to act in the best interests of its "
     "clients, a firm should consider transmitting client orders",
     [("mifid2", "art-24", "1")], []),
    # q-1.17
    ("Article 4(1)(41) of MiFID II defines DEA as arrangements where a member [...] for the purposes "
     "of the report to be published under Article 65(6) of the Delegated Regulation (which is "
     "consistent with the RTS 28 report).",
     [("mifid2", "art-4", "1.41"), ("dr-2017-565", "art-65", "6")], []),
    # q-6.2 (the bare Article 40(5) is resolved by a reference_override, not here)
    ("Article 38(1)(d) of the MiFID II Delegated Regulation states that “investment firms which "
     "provide advice [...]”. [...] This is consistent with Article 40(5), which states that, during "
     "the placing process",
     [("dr-2017-565", "art-38", "1.d")], ["Article 40(5)"]),
    # q-7.4
    ("EU/EEA firms subject to MiFID II inducements rules must comply with these requirements "
     "(Article 24, paragraphs (7), (8) and (9), and the relevant level two provisions)",
     [], ["Article 24, paragraphs (7), (8) and (9)"]),
    # q-7.10: "DD" alias
    ("This could involve apportioning costs according to the expected relevance (Article 13(8) of "
     "the DD) (See also Q&A1).",
     [("dd-2017-593", "art-13", "8")], []),
    # q-8.8: ESMA's own typo, no "of"
    ("on the overall value of the portfolio, as required under Article 62(1) the MiFID II "
     "Delegated Regulation;",
     [("dr-2017-565", "art-62", "1")], []),
    # q-9.24: a recital listed with an article
    ("In accordance with Article 50(5) and Recital 75 of the MiFID II Delegated Regulation, the "
     "information on costs and charges",
     [("dr-2017-565", "art-50", "5"), ("dr-2017-565", "rec-75", None)], []),
    # q-13.3 and q-1.17: acts outside the corpus
    ("a structured UCITS as referred to in the second subparagraph of Article 36(1) of Regulation "
     "(EU) No 583/2010; [...] in accordance with Article 3(3) of RTS 28).",
     [], ["Article 36(1) of Regulation (EU) No 583/2010", "Article 3(3) of RTS 28"]),
]  # fmt: skip


@pytest.mark.parametrize(("text", "resolved", "unresolved"), ESMA)
def test_esma_sentences(
    x: ReferenceExtractor,
    text: str,
    resolved: list[tuple[str, str, str | None]],
    unresolved: list[str],
) -> None:
    out = x.extract(text)
    assert refs(x, text) == resolved
    assert out.unresolved == unresolved


# --- CNMV FAQ ----------------------------------------------------------------------------------
# The citations are written as the FAQ writes them; the sentences around them are invented,
# because the CNMV publishes no licence to reproduce its text (ADR 0020).

CNMV = [
    # P&R 3.10 / 3.12
    ("como exige el artículo 11.2 de la Directiva Delegada. Por eso,",
     [("dd-2017-593", "art-11", "2")], []),
    ("¿Es más estricto el criterio del art. 11.2.a) de la Directiva Delegada de MiFID II?",
     [("dd-2017-593", "art-11", "2.a")], []),
    # P&R 5.2 and 11.12: the act's own number after the alias is accepted
    ("según el art. 3 del Reglamento Delegado 565/2017 para informar en soporte duradero",
     [("dr-2017-565", "art-3", None)], []),
    # P&R 11.12: the bare "artículo 50.1" is resolved by a reference_override, not here
    ("los datos del art. 60.2 del Reglamento Delegado 565/2017. Además, el artículo 50.1 deja "
     "fuera este servicio",
     [("dr-2017-565", "art-60", "2")], ["artículo 50.1"]),
    # P&R 12.3
    ("el artículo 214 de la LMVSI pide diversificar",
     [("ley-6-2023", "art-214", None)], []),
    # P&R 15.3
    ("ni el artículo 16.7 de MiFID II ni el artículo 76 del Reglamento Delegado de MiFID II "
     "permiten esa lectura",
     [("mifid2", "art-16", "7"), ("dr-2017-565", "art-76", None)], []),
    # P&R 15.4: "RD 565/2017" (the CNMV's abbreviation) and a bare repetition
    ("el artículo 76.9 del RD 565/2017 obliga a guardar un registro [...] en los términos del "
     "propio artículo 76.9.",
     [("dr-2017-565", "art-76", "9")], []),
    # P&R 2.2 and 21.9: acts outside the corpus
    ("el artículo 134.2 del RD 813/2023 se dirige a los distribuidores [...] El "
     "artículo 12.i. de la Guía Técnica 4/2017 añade",
     [], ["artículo 134.2 del RD 813/2023", "artículo 12.i. de la Guía Técnica 4/2017"]),
]  # fmt: skip


@pytest.mark.parametrize(("text", "resolved", "unresolved"), CNMV)
def test_cnmv_sentences(
    x: ReferenceExtractor,
    text: str,
    resolved: list[tuple[str, str, str | None]],
    unresolved: list[str],
) -> None:
    out = x.extract(text)
    assert refs(x, text) == resolved
    assert out.unresolved == unresolved


# --- longest alias and the other-act safeguard ------------------------------------------------


def test_longest_alias_wins(x: ReferenceExtractor) -> None:
    assert refs(x, "Article 54 of the MiFID II Delegated Regulation") == [
        ("dr-2017-565", "art-54", None)
    ]
    assert refs(x, "Article 54 of MiFID II") == [("mifid2", "art-54", None)]
    assert refs(x, "artículo 11 de la Directiva Delegada de MiFID II") == [
        ("dd-2017-593", "art-11", None)
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Article 3(3) of the Delegated Regulation (EU) 2017/576",  # RTS 28, not 2017/565
        "Article 19(4) of MiFID I",  # not MiFID II
        "artículo 5 del Reglamento Delegado (UE) 2017/653",  # PRIIPs RTS
    ],
)
def test_alias_followed_by_another_act_number_is_unresolved(
    x: ReferenceExtractor, text: str
) -> None:
    out = x.extract(text)
    assert out.resolved == [] and out.unresolved == [text]


def test_ranges_and_paragraph_lists(x: ReferenceExtractor) -> None:
    assert [u for _, u, _ in refs(x, "Articles 40 to 43 of the Delegated Regulation")] == [
        "art-40", "art-41", "art-42", "art-43",
    ]  # fmt: skip
    assert refs(x, "Article 24(1), (2) and (3) of MiFID II") == [
        ("mifid2", "art-24", "1"), ("mifid2", "art-24", "2"), ("mifid2", "art-24", "3"),
    ]  # fmt: skip
    long_range = refs(x, "Articles 1 to 50 of MiFID II")  # too long: not expanded
    assert [u for _, u, _ in long_range] == ["art-1", "art-50"]


# --- lower-case heads, recitals and annexes (real ESMA35-43-349 wording) --------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Q&A 9.14
        ("Based on article 50(8) of the MiFID II Delegated Regulation, when calculating costs",
         [("dr-2017-565", "art-50", "8")]),
        # Q&A 9.29
        ("firms may base their ex-ante costs and charges disclosures on an assumed amount, as per "
         "Recital 78 of the MiFID II Delegated Regulation.", [("dr-2017-565", "rec-78", None)]),
        # Q&A 11.3
        ("treated, on request, as a professional client under Section II of Annex II of MiFID II?",
         [("mifid2", "annex-ii", None)]),
        # Q&A 9.24: the recital is found once, not twice
        ("In accordance with Article 50(5) and Recital 75 of the MiFID II Delegated Regulation",
         [("dr-2017-565", "art-50", "5"), ("dr-2017-565", "rec-75", None)]),
    ],
)  # fmt: skip
def test_recitals_annexes_and_lowercase(
    x: ReferenceExtractor, text: str, expected: list[tuple[str, str, str | None]]
) -> None:
    assert refs(x, text) == expected


def test_recital_of_an_act_outside_the_corpus(x: ReferenceExtractor) -> None:
    out = x.extract("The wording in Recital 2 of RTS 28 on any entity")  # Q&A 1.24
    assert out.resolved == [] and out.unresolved == ["Recital 2 of RTS 28"]
