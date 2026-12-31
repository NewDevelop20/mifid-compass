"""Parse every downloaded source in the manifest into `data/processed/<id>.json`.

Usage:
    uv run python -m mifid_compass.ingest.parse [--only ID ...]

Sources whose raw file is missing (not downloaded yet) or whose parser is not
implemented yet are reported and skipped.
"""

import argparse
import logging
import sys
from collections.abc import Callable
from pathlib import Path

from mifid_compass.config import Settings, get_settings
from mifid_compass.ingest.html_boe import parse_boe_html
from mifid_compass.ingest.manifest import ParserName, Source, load_manifest
from mifid_compass.ingest.md_eurlex import parse_eurlex_md
from mifid_compass.ingest.md_qa import parse_md_qa
from mifid_compass.ingest.pdf_guidelines import parse_guidelines_pdf
from mifid_compass.ingest.pdf_qa import Profile, parse_qa_pdf
from mifid_compass.ingest.schema import LegalDocument

log = logging.getLogger(__name__)

ParserFn = Callable[[Source, Path], LegalDocument]


def _boe(src: Source, path: Path) -> LegalDocument:
    doc = parse_boe_html(path.read_bytes(), src.id, str(src.url) if src.url else None, src.layer)
    return doc.model_copy(update={"title": doc.title or src.title})


def _guidelines(src: Source, path: Path) -> LegalDocument:
    doc = parse_guidelines_pdf(path, src.id, src.title, str(src.url) if src.url else None,
                               src.language)  # fmt: skip
    return doc.model_copy(update={"version_date": src.version_date})


def _eurlex(src: Source, path: Path) -> LegalDocument:
    recitals = src.recitals_from.read_text(encoding="utf-8") if src.recitals_from else None
    return parse_eurlex_md(path.read_text(encoding="utf-8"), src.id, src.title, src.layer,
                           src.language, str(src.url) if src.url else None,
                           recitals_md=recitals)  # fmt: skip


def _md_qa(src: Source, path: Path) -> LegalDocument:
    return parse_md_qa(path.read_text(encoding="utf-8"), src.id, src.title, src.language,
                       str(src.url) if src.url else None)  # fmt: skip


def _qa(profile: Profile) -> ParserFn:
    def parse(src: Source, path: Path) -> LegalDocument:
        return parse_qa_pdf(path, profile, src.id, src.title,
                            str(src.url) if src.url else None, src.language)  # fmt: skip

    return parse


PARSERS: dict[ParserName, ParserFn] = {
    ParserName.BOE_HTML: _boe,
    ParserName.EURLEX_MD: _eurlex,
    ParserName.ESMA_GUIDELINES_PDF: _guidelines,
    ParserName.ESMA_QA_PDF: _qa(Profile.ESMA),
    ParserName.CNMV_QA_PDF: _qa(Profile.CNMV),
    ParserName.ESMA_QA_MD: _md_qa,
}


def run(settings: Settings, only: set[str] | None = None) -> tuple[list[str], list[str]]:
    manifest = load_manifest(settings.manifest_path)
    out_dir = settings.data_dir / "processed"
    out_dir.mkdir(parents=True, exist_ok=True)
    done: list[str] = []
    skipped: list[str] = []
    for src in manifest.sources:
        if only and src.id not in only:
            continue
        raw = src.local_path if src.local_path else settings.raw_dir / src.filename
        parser = PARSERS.get(src.parser) if src.parser else None
        if parser is None:
            log.warning("skip %s: parser %s not implemented yet", src.id, src.parser)
            skipped.append(src.id)
            continue
        if not raw.exists():
            log.warning("skip %s: %s not downloaded", src.id, raw)
            skipped.append(src.id)
            continue
        doc = parser(src, raw).model_copy(
            update={"regulation": src.regulation, "status": src.status.value}
        )
        (out_dir / f"{src.id}.json").write_text(doc.model_dump_json(indent=2), encoding="utf-8")
        paragraphs = sum(len(u.paragraphs) for u in doc.units)
        log.info("ok   %s: %d units, %d paragraphs", src.id, len(doc.units), paragraphs)
        done.append(src.id)
    return done, skipped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--only", nargs="*", help="source ids to parse")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    run(get_settings(), only=set(args.only) if args.only else None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
