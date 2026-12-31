"""Retrieval pipeline used by the generator: one builder for `ask` and `eval.generation`.

Heavy dependencies (torch, Qdrant) are imported inside `build_pipeline`, so importing this
module stays cheap.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from mifid_compass.config import Settings
from mifid_compass.llm import LLM
from mifid_compass.retrieval.hybrid import Hit

if TYPE_CHECKING:
    from qdrant_client import QdrantClient

    from mifid_compass.index.embedder import Embedder
    from mifid_compass.retrieval.layered import RetrievalConfig


class MissingCollectionError(RuntimeError):
    """The Qdrant collection to search has not been built."""


@dataclass
class Pipeline:
    client: "QdrantClient"
    collection: str
    retriever: Callable[[str, int], list[Hit]]
    embedder: "Embedder"
    titles: dict[str, str] = field(default_factory=dict)
    _closers: list[Callable[[], Any]] = field(default_factory=list)

    def close(self) -> None:
        for close in self._closers:
            close()


def build_pipeline(
    settings: Settings, rcfg: "RetrievalConfig", llm: LLM | None = None,
    collection: str | None = None,
) -> Pipeline:  # fmt: skip
    """Retriever over `collection` (default MIFID_QDRANT_COLLECTION) configured by `rcfg`.

    `llm` is only used by the bilingual query (translation), when it is enabled.
    """
    from mifid_compass.index import store
    from mifid_compass.index.docstore import DocStore
    from mifid_compass.index.embedder import BGEM3Embedder
    from mifid_compass.ingest.manifest import load_manifest
    from mifid_compass.retrieval.bilingual import QueryTranslator
    from mifid_compass.retrieval.citations import CitationLookup
    from mifid_compass.retrieval.graph import GraphExpander
    from mifid_compass.retrieval.layered import retrieve
    from mifid_compass.retrieval.rerank import CrossEncoderReranker, Reranker
    from mifid_compass.retrieval.siblings import attach_siblings

    name = collection or settings.qdrant_collection
    client = store.connect(settings.qdrant_url, settings.qdrant_path)
    if not client.collection_exists(name):
        client.close()
        raise MissingCollectionError(
            f"collection {name!r} does not exist: build it with index.build"
        )
    docstore = DocStore(settings.docstore_for(name))
    embedder = BGEM3Embedder(settings.embedding_model)
    reranker: Reranker | None = None
    if rcfg.rerank.enabled:
        reranker = CrossEncoderReranker(settings.reranker_model,
                                        max_length=rcfg.rerank.max_length,
                                        batch_size=rcfg.rerank.batch_size)  # fmt: skip
    citations = CitationLookup.from_config(rcfg.citations) if rcfg.citations.enabled else None
    expander = (GraphExpander.from_config(rcfg.expansion, rcfg.citations.acts_config)
                if rcfg.expansion.enabled else None)  # fmt: skip
    translator = (QueryTranslator(llm, rcfg.bilingual.cache_path)
                  if rcfg.bilingual.enabled and llm is not None else None)  # fmt: skip
    titles: dict[str, str] = {}
    if settings.manifest_path.exists():
        titles = {s.id: s.title for s in load_manifest(settings.manifest_path).sources}

    def retriever(question: str, k: int) -> list[Hit]:
        hits = retrieve(client, name, embedder, question, rcfg, k=k, docstore=docstore,
                        reranker=reranker, citations=citations, expander=expander,
                        translator=translator)  # fmt: skip
        attach_siblings(hits, docstore)
        return hits

    return Pipeline(client, name, retriever, embedder, titles, [docstore.close, client.close])
