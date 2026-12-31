import json
from pathlib import Path

import httpx
import yaml

from mifid_compass.config import Settings
from mifid_compass.ingest.download import LOCK_FILENAME, run

SOURCES = [
    {
        "id": "law",
        "title": "Law",
        "layer": "level_1",
        "format": "html",
        "language": "en",
        "url": "https://example.test/law",
    },
    {
        "id": "guide",
        "title": "Guide",
        "layer": "level_3_guidelines",
        "format": "pdf",
        "language": "en",
        "url": "https://example.test/guide.pdf",
    },
    {
        "id": "blocked",
        "title": "Blocked",
        "layer": "level_1",
        "format": "html",
        "language": "en",
        "url": "https://example.test/blocked",
    },
    {
        "id": "pending",
        "title": "Pending",
        "layer": "level_3_qa",
        "format": "pdf",
        "language": "en",
        "url": None,
    },
]


def _handler(request: httpx.Request) -> httpx.Response:
    match request.url.path:
        case "/law":
            return httpx.Response(200, content=b"<html><body>Article 1</body></html>")
        case "/guide.pdf":
            return httpx.Response(200, content=b"%PDF-1.7 fake")
        case "/blocked":  # EUR-Lex style bot challenge
            return httpx.Response(202, content=b"")
    return httpx.Response(404)


def _settings(tmp_path: Path) -> Settings:
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(yaml.safe_dump({"sources": SOURCES}), encoding="utf-8")
    return Settings(data_dir=tmp_path, manifest_path=manifest)


def test_download_writes_files_and_lock(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    client = httpx.Client(transport=httpx.MockTransport(_handler))

    done, failed = run(settings, client=client)

    assert {r.id for r in done} == {"law", "guide"}
    assert failed == ["blocked"]
    assert (settings.raw_dir / "law.html").read_bytes().startswith(b"<html")
    lock = json.loads((settings.raw_dir / LOCK_FILENAME).read_text())
    assert set(lock) == {"law", "guide"}
    assert len(lock["guide"]["sha256"]) == 64


def test_download_skips_already_downloaded(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    client = httpx.Client(transport=httpx.MockTransport(_handler))
    run(settings, only={"law"}, client=client)

    done, _ = run(settings, only={"law"}, client=client)
    assert done == []

    done, _ = run(settings, only={"law"}, force=True, client=client)
    assert [r.id for r in done] == ["law"]
