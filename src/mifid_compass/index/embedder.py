"""Text embedders producing a dense vector and a sparse (lexical) vector per text.

`BGEM3Embedder` reimplements BAAI/bge-m3's dense + sparse heads on top of
`transformers` (same maths as FlagEmbedding's `BGEM3FlagModel`, without its extra
dependencies):

- dense  = L2-normalised hidden state of the [CLS] token (1024 dims);
- sparse = ReLU(sparse_linear(hidden_states)) per token, max-pooled per token id,
  special tokens removed. These learned weights act like BM25 term weights.

`HashingEmbedder` is a deterministic, dependency-free stand-in for tests and smoke runs.
"""

import hashlib
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class Embedding:
    dense: list[float]
    sparse: dict[int, float]


class Embedder(Protocol):
    name: str
    dim: int

    def embed_documents(self, texts: Sequence[str]) -> list[Embedding]: ...

    def embed_query(self, text: str) -> Embedding: ...

    def count_tokens(self, text: str) -> int: ...


class BGEM3Embedder:
    """BAAI/bge-m3 on CPU (or CUDA if available and requested)."""

    def __init__(
        self,
        model_name: str = "BAAI/bge-m3",
        device: str = "cpu",
        max_length: int = 1024,
        batch_size: int = 8,
        threads: int | None = None,
    ) -> None:
        import torch
        from huggingface_hub import hf_hub_download
        from transformers import AutoModel, AutoTokenizer

        if threads:
            torch.set_num_threads(threads)
        self.name = model_name
        self.device = device
        self.max_length = max_length
        self.batch_size = batch_size
        self._torch = torch
        self.tokenizer: Any = AutoTokenizer.from_pretrained(model_name)
        self.model: Any = AutoModel.from_pretrained(model_name).to(device).eval()
        hidden = int(self.model.config.hidden_size)
        self.dim = hidden
        self.sparse_linear: Any = torch.nn.Linear(hidden, 1)
        state = torch.load(
            hf_hub_download(model_name, "sparse_linear.pt"), map_location=device, weights_only=True
        )
        self.sparse_linear.load_state_dict(state)
        self.sparse_linear.to(device).eval()
        self._skip_ids = {
            self.tokenizer.cls_token_id,
            self.tokenizer.eos_token_id,
            self.tokenizer.pad_token_id,
            self.tokenizer.unk_token_id,
        }

    def count_tokens(self, text: str) -> int:
        # verbose=False: counting a long parent (> 8192 tokens) is fine, it is never embedded
        return len(self.tokenizer(text, add_special_tokens=False, verbose=False)["input_ids"])

    def _encode_batch(self, texts: Sequence[str]) -> list[Embedding]:
        torch = self._torch
        enc = self.tokenizer(
            list(texts),
            padding=True,
            truncation=True,
            max_length=self.max_length,
            return_tensors="pt",
        ).to(self.device)
        with torch.inference_mode():
            hidden = self.model(**enc).last_hidden_state  # [B, T, H]
            dense = torch.nn.functional.normalize(hidden[:, 0], dim=-1)
            weights = torch.relu(self.sparse_linear(hidden)).squeeze(-1)  # [B, T]
        out: list[Embedding] = []
        ids = enc["input_ids"].tolist()
        w = weights.float().cpu().tolist()
        for i in range(len(texts)):
            sparse: dict[int, float] = {}
            for tok, weight in zip(ids[i], w[i], strict=True):
                if tok in self._skip_ids or weight <= 0:
                    continue
                if weight > sparse.get(tok, 0.0):
                    sparse[tok] = weight
            out.append(Embedding(dense=dense[i].float().cpu().tolist(), sparse=sparse))
        return out

    def embed_documents(self, texts: Sequence[str]) -> list[Embedding]:
        # Sort by length so batches pad little; restore the original order at the end.
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        result: list[Embedding | None] = [None] * len(texts)
        for start in range(0, len(order), self.batch_size):
            idx = order[start : start + self.batch_size]
            for i, emb in zip(idx, self._encode_batch([texts[i] for i in idx]), strict=True):
                result[i] = emb
        return [e for e in result if e is not None]

    def embed_query(self, text: str) -> Embedding:
        return self._encode_batch([text])[0]


_WORD_RE = re.compile(r"\w+", re.UNICODE)


class HashingEmbedder:
    """Deterministic bag-of-words embedder (feature hashing). For tests only."""

    def __init__(self, dim: int = 64) -> None:
        self.name = f"hashing-{dim}"
        self.dim = dim

    @staticmethod
    def _bucket(word: str, size: int) -> int:
        return int(hashlib.md5(word.encode()).hexdigest()[:8], 16) % size

    def count_tokens(self, text: str) -> int:
        return len(_WORD_RE.findall(text))

    def _embed(self, text: str) -> Embedding:
        words = [w.lower() for w in _WORD_RE.findall(text)]
        dense = [0.0] * self.dim
        sparse: dict[int, float] = {}
        for w in words:
            dense[self._bucket(w, self.dim)] += 1.0
            key = self._bucket(w, 2**20)
            sparse[key] = sparse.get(key, 0.0) + 1.0
        norm = math.sqrt(sum(x * x for x in dense)) or 1.0
        return Embedding(dense=[x / norm for x in dense], sparse=sparse)

    def embed_documents(self, texts: Sequence[str]) -> list[Embedding]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> Embedding:
        return self._embed(text)
