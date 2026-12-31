from pathlib import Path

import pytest
from pydantic import ValidationError

from mifid_compass.ingest.manifest import Manifest, load_manifest

REPO_MANIFEST = Path(__file__).resolve().parents[1] / "data" / "manifest.yaml"


def test_repo_manifest_is_valid() -> None:
    manifest = load_manifest(REPO_MANIFEST)
    assert manifest.sources
    assert manifest.get("ley-6-2023-es").filename == "ley-6-2023-es.html"
    assert manifest.get("mifid2-en").local_path == Path(
        "sources/Consolidated-TEXT-32014L0065-EN-06.06.2026.md"
    )


def test_consolidated_acts_take_recitals_from_the_original() -> None:
    manifest = load_manifest(REPO_MANIFEST)
    root = REPO_MANIFEST.parents[1]
    consolidated = [s for s in manifest.sources if s.recitals_from is not None]
    assert {s.id for s in consolidated} == {
        "mifid2-en", "mifid2-es", "mifir-en", "dr-2017-565-en", "dd-2017-593-en",
    }  # fmt: skip
    for s in consolidated:
        assert s.recitals_from is not None and s.recitals_from.parent == Path("sources/original")
        assert s.notes and "CELEX 0" in s.notes and s.version_date is not None
        if (root / s.recitals_from).exists():
            assert (root / s.local_path).exists()  # type: ignore[operator]


def test_duplicate_ids_are_rejected() -> None:
    src = {"id": "a", "title": "A", "layer": "level_1", "format": "html", "language": "en"}
    with pytest.raises(ValidationError, match="Duplicate"):
        Manifest.model_validate({"sources": [src, src]})


def test_invalid_id_is_rejected() -> None:
    src = {"id": "Bad Id", "title": "A", "layer": "level_1", "format": "html", "language": "en"}
    with pytest.raises(ValidationError):
        Manifest.model_validate({"sources": [src]})
