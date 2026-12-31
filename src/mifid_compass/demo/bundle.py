"""Write the folder of the live demo's Space, with a public copy of the index (ADR 0019).

A public Space shows all its files, so the copy of the index only holds documents whose
publisher allows reuse (`publishers` in configs/demo.yaml). Vectors are copied, not computed
again, so the result is the index that a build without those documents would give.

It writes files and uploads nothing.

Usage (after index.build and retrieval.graph):
    uv run python -m mifid_compass.demo.bundle [--out data/demo/space]
"""

import argparse
import json
import logging
import shutil
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from mifid_compass.config import Settings, get_settings
from mifid_compass.demo.config import load_demo_config

if TYPE_CHECKING:
    from qdrant_client import QdrantClient

    from mifid_compass.index.docstore import DocStore

log = logging.getLogger(__name__)

APP_DIR = Path("demo/live")
PACKAGE_DIR = Path("src/mifid_compass")
# what the live service reads, at the same relative paths as in the repository
CONFIGS = ("demo", "eval", "generation", "live", "retrieval", "scope")
GRAPH_PATH = Path("data/index/reference_graph.json")

Allowed = Callable[[str], bool]  # by manifest id


@dataclass
class IndexStats:
    kept: int = 0
    dropped: int = 0


def copy_collection(
    source: "QdrantClient", target: "QdrantClient", name: str, allowed: Allowed
) -> IndexStats:
    """Copy the points of allowed documents, with their vectors and payload."""
    from qdrant_client import models

    from mifid_compass.index import store

    vectors = source.get_collection(name).config.params.vectors
    if not isinstance(vectors, dict):
        raise ValueError(f"{name}: expected named vectors")
    store.ensure_collection(target, name, vectors[store.DENSE].size)
    stats = IndexStats()
    offset = None
    while True:
        records, offset = source.scroll(name, limit=256, offset=offset, with_payload=True,
                                        with_vectors=True)  # fmt: skip
        kept = [r for r in records if allowed(str((r.payload or {})["doc_id"]))]
        if kept:
            target.upsert(name, wait=True, points=[
                models.PointStruct(id=r.id, payload=r.payload, vector=r.vector)  # type: ignore[arg-type]
                for r in kept
            ])  # fmt: skip
        stats.kept += len(kept)
        stats.dropped += len(records) - len(kept)
        if offset is None:
            return stats


def copy_docstore(source: "DocStore", target: "DocStore", allowed: Allowed) -> IndexStats:
    chunks = source.all()
    kept = [c for c in chunks if allowed(c.doc_id)]
    target.replace_documents({c.doc_id for c in kept}, kept)
    return IndexStats(len(kept), len(chunks) - len(kept))


def copy_graph(source: Path, target: Path, allowed: Allowed) -> IndexStats:
    """Keep the units of allowed documents; the units they cite are acts, always public."""
    data = json.loads(source.read_text(encoding="utf-8"))
    kept = {k: v for k, v in data["graph"].items() if allowed(k.split(":", 1)[0])}
    dropped = len(data["graph"]) - len(kept)
    data |= {"graph": kept, "units": len(kept), "edges": sum(len(v) for v in kept.values())}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return IndexStats(len(kept), dropped)


def copy_files(root: Path, out: Path) -> None:
    """The app, the package and the configs, laid out as in the repository."""
    shutil.copytree(root / APP_DIR, out, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))  # fmt: skip
    shutil.copytree(root / PACKAGE_DIR, out / PACKAGE_DIR,
                    ignore=shutil.ignore_patterns("__pycache__"))  # fmt: skip
    (out / "configs").mkdir()
    for name in CONFIGS:
        shutil.copyfile(root / f"configs/{name}.yaml", out / f"configs/{name}.yaml")
    (out / "data").mkdir()
    shutil.copyfile(root / "data/manifest.yaml", out / "data/manifest.yaml")
    shutil.copyfile(root / "LICENSE", out / "LICENSE")


def bundle(settings: Settings, out: Path) -> dict[str, IndexStats]:
    from mifid_compass.index import store
    from mifid_compass.index.docstore import DocStore

    demo = load_demo_config()
    name = settings.qdrant_collection

    def allowed(doc_id: str) -> bool:
        return demo.publisher_of(doc_id) is not None

    copy_files(Path(), out)
    source = store.connect(settings.qdrant_url, settings.qdrant_path)
    target = store.connect(path=out / "data/index/qdrant")
    docs_in, docs_out = (
        DocStore(settings.docstore_path),
        DocStore(out / "data/index/docstore.sqlite"),
    )
    try:
        return {
            "searchable chunks": copy_collection(source, target, name, allowed),
            "stored chunks": copy_docstore(docs_in, docs_out, allowed),
            "graph units": copy_graph(GRAPH_PATH, out / GRAPH_PATH, allowed),
        }
    finally:
        for resource in (source, target, docs_in, docs_out):
            resource.close()


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("--out", type=Path, default=Path("data/demo/space"))
    args = parser.parse_args(argv)
    if args.out.exists() and any(args.out.iterdir()):
        log.error("%s is not empty: remove it or choose another --out", args.out)
        return 1
    for what, stats in bundle(get_settings(), args.out).items():
        log.info("%s: %d copied, %d left out", what, stats.kept, stats.dropped)
    log.info("%s is ready; nothing has been uploaded", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
