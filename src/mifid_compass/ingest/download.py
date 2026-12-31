"""Download the sources listed in the manifest into `data/raw/`.

Usage:
    uv run python -m mifid_compass.ingest.download [--only ID ...] [--force]

A lock file (`data/raw/download.lock.json`) records the retrieval timestamp,
final URL, size and SHA-256 of every file, so ingestion is reproducible.
"""

import argparse
import hashlib
import json
import logging
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

from mifid_compass.config import Settings, get_settings
from mifid_compass.ingest.manifest import Source, SourceFormat, load_manifest

log = logging.getLogger(__name__)

LOCK_FILENAME = "download.lock.json"


class DownloadError(RuntimeError):
    pass


@dataclass(frozen=True)
class DownloadRecord:
    id: str
    url: str
    path: str
    sha256: str
    bytes: int
    retrieved_at: str


def _validate_payload(source: Source, response: httpx.Response) -> None:
    # EUR-Lex answers bot-protection challenges with 202 and an empty body.
    if response.status_code != 200:
        raise DownloadError(f"{source.id}: unexpected HTTP {response.status_code}")
    body = response.content
    if not body:
        raise DownloadError(f"{source.id}: empty response body")
    if source.format is SourceFormat.PDF and not body.startswith(b"%PDF"):
        raise DownloadError(f"{source.id}: expected a PDF, got something else")
    if source.format is SourceFormat.HTML and b"<html" not in body[:4096].lower():
        raise DownloadError(f"{source.id}: expected HTML, got something else")


def download_source(client: httpx.Client, source: Source, raw_dir: Path) -> DownloadRecord:
    if source.url is None:
        raise DownloadError(f"{source.id}: no URL in manifest")
    response = client.get(str(source.url))
    _validate_payload(source, response)

    raw_dir.mkdir(parents=True, exist_ok=True)
    target = raw_dir / source.filename
    tmp = target.with_suffix(target.suffix + ".part")
    tmp.write_bytes(response.content)
    tmp.replace(target)

    return DownloadRecord(
        id=source.id,
        url=str(response.url),
        path=target.as_posix(),
        sha256=hashlib.sha256(response.content).hexdigest(),
        bytes=len(response.content),
        retrieved_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )


def _load_lock(path: Path) -> dict[str, dict[str, object]]:
    if not path.exists():
        return {}
    data: dict[str, dict[str, object]] = json.loads(path.read_text(encoding="utf-8"))
    return data


def run(
    settings: Settings,
    only: set[str] | None = None,
    force: bool = False,
    client: httpx.Client | None = None,
) -> tuple[list[DownloadRecord], list[str]]:
    manifest = load_manifest(settings.manifest_path)
    raw_dir = settings.raw_dir
    lock_path = raw_dir / LOCK_FILENAME
    lock = _load_lock(lock_path)

    owns_client = client is None
    client = client or httpx.Client(
        timeout=settings.http_timeout_s,
        follow_redirects=True,
        headers={"User-Agent": settings.user_agent},
    )
    done: list[DownloadRecord] = []
    failed: list[str] = []
    try:
        for source in manifest.sources:
            if only and source.id not in only:
                continue
            if source.local_path is not None:
                log.info("skip %s: committed at %s", source.id, source.local_path)
                continue
            if source.url is None:
                log.warning("skip %s: no URL yet (%s)", source.id, source.notes or "")
                continue
            if not force and source.id in lock and (raw_dir / source.filename).exists():
                log.info("skip %s: already downloaded", source.id)
                continue
            try:
                record = download_source(client, source, raw_dir)
            except (DownloadError, httpx.HTTPError) as exc:
                log.error("fail %s: %s", source.id, exc)
                failed.append(source.id)
                continue
            lock[source.id] = asdict(record)
            done.append(record)
            log.info("ok   %s (%d bytes)", source.id, record.bytes)
    finally:
        if owns_client:
            client.close()

    if done:
        raw_dir.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(json.dumps(lock, indent=2, sort_keys=True), encoding="utf-8")
    return done, failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--only", nargs="*", help="source ids to download")
    parser.add_argument("--force", action="store_true", help="re-download existing files")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    _, failed = run(get_settings(), only=set(args.only) if args.only else None, force=args.force)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
