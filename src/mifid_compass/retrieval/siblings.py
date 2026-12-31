"""The rest of a paragraph ("apartado") when the search only found one piece of it.

A long apartado is split into several children. The conditions of a list can then end up in
different chunks: Article 25(4) of MiFID II needs four, and the one that answers "when can a
firm skip the appropriateness test" best holds conditions (b) to (d) but not (a). This module
attaches to every hit the other children of its unit that share an apartado with it. It does
not change the hits or their order; `generation.context` decides what fits in the prompt.
"""

from collections.abc import Sequence

from mifid_compass.chunking.structural import Chunk
from mifid_compass.index.docstore import DocStore
from mifid_compass.retrieval.hybrid import Hit


def attach_siblings(hits: Sequence[Hit], docstore: DocStore) -> None:
    """Set `hit.siblings`, in document order. A unit without numbered paragraphs has none."""
    units: dict[str, list[Chunk]] = {}
    for hit in hits:
        parent_id, refs = hit.chunk.parent_id, set(hit.chunk.paragraph_refs)
        if parent_id is None or not refs:
            hit.siblings = []
            continue
        if parent_id not in units:
            units[parent_id] = docstore.children(parent_id)
        hit.siblings = [
            c
            for c in units[parent_id]
            if c.chunk_id != hit.chunk.chunk_id and refs & set(c.paragraph_refs)
        ]
