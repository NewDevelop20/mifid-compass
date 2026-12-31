"""Build small synthetic PDFs that mimic the layout of ESMA / CNMV documents."""

from dataclasses import dataclass

import pymupdf

BODY = 11.0
FOOTNOTE = 8.0


@dataclass
class Text:
    text: str
    x: float = 71
    size: float = BODY
    bold: bool = False
    italic: bool = False
    gap: float = 14.5  # vertical advance before this line


def _font(t: Text) -> str:
    if t.bold:
        return "hebo"
    if t.italic:
        return "heit"
    return "helv"


def build_pdf(pages: list[list[Text]]) -> bytes:
    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page(width=595, height=842)
        y = 90.0
        for t in lines:
            y += t.gap
            page.insert_text((t.x, y), t.text, fontsize=t.size, fontname=_font(t))
        # running footer and page number, both to be removed by the extractor
        page.insert_text((85, 800), "Running footer text", fontsize=FOOTNOTE)
        page.insert_text((515, 790), str(doc.page_count), fontsize=BODY)
    data: bytes = doc.tobytes()
    return data


def para(text: str, gap: float = 27.0, **kw: object) -> Text:
    return Text(text, gap=gap, **kw)  # type: ignore[arg-type]
