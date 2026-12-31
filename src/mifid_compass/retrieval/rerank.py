"""Cross-encoder reranking with BAAI/bge-reranker-v2-m3 (or MIFID_RERANKER_MODEL).

The reranker reads the question and a candidate together and outputs one relevance
logit, which is much more precise than comparing two independent embeddings, and much
slower: one forward pass per (question, candidate) pair. So only the top `top_n`
candidates of the first-stage retrieval are rescored; the rest keep their order after them.

Each candidate is scored on the child text *with its contextual header* (act, article,
heading), the same text that was embedded. Implemented directly with transformers
(`AutoModelForSequenceClassification`), like the embedder: no FlagEmbedding dependency.
"""

from collections.abc import Sequence
from dataclasses import replace
from typing import Any, Protocol

from mifid_compass.retrieval.hybrid import Hit


class Reranker(Protocol):
    name: str

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        """Relevance of each passage to the query (higher is better)."""
        ...


class CrossEncoderReranker:
    """bge-reranker-v2-m3 on CPU: XLM-RoBERTa large with a one-logit classification head."""

    def __init__(
        self,
        model_name: str = "BAAI/bge-reranker-v2-m3",
        device: str = "cpu",
        max_length: int = 512,
        batch_size: int = 8,
        threads: int | None = None,
    ) -> None:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        if threads:
            torch.set_num_threads(threads)
        self.name = model_name
        self.device = device
        self.max_length = max_length
        self.batch_size = batch_size
        self._torch = torch
        self.tokenizer: Any = AutoTokenizer.from_pretrained(model_name)
        self.model: Any = (
            AutoModelForSequenceClassification.from_pretrained(model_name).to(device).eval()
        )

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        torch = self._torch
        # sorted by length so a batch pads little; original order restored at the end
        order = sorted(range(len(passages)), key=lambda i: len(passages[i]))
        out: list[float] = [0.0] * len(passages)
        for start in range(0, len(order), self.batch_size):
            idx = order[start : start + self.batch_size]
            enc = self.tokenizer(
                [query] * len(idx),
                [passages[i] for i in idx],
                padding=True,
                truncation="only_second",
                max_length=self.max_length,
                return_tensors="pt",
            ).to(self.device)
            with torch.inference_mode():
                logits = self.model(**enc).logits.view(-1).float().cpu().tolist()
            for i, value in zip(idx, logits, strict=True):
                out[i] = float(value)
        return out


def passage(hit: Hit) -> str:
    """What the cross-encoder reads: the child's header + body."""
    return hit.chunk.text


def rerank(query: str, hits: Sequence[Hit], reranker: Reranker, top_n: int) -> list[Hit]:
    """Rescore the first `top_n` hits and sort them by reranker score; keep the tail as is.

    The reranker score replaces `score` (the first-stage score is kept in
    ``extra["first_stage_score"]``) so a later fusion can use the new order.
    """
    head, tail = list(hits[:top_n]), list(hits[top_n:])
    if not head:
        return list(tail)
    scores = reranker.score(query, [passage(h) for h in head])
    rescored = [
        replace(h, score=s, extra={**h.extra, "first_stage_score": h.score, "rerank_score": s})
        for h, s in zip(head, scores, strict=True)
    ]
    rescored.sort(key=lambda h: -h.score)  # stable: ties keep the first-stage order
    return rescored + tail
