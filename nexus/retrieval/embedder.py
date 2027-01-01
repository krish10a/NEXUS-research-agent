"""Local 384-d embeddings via ONNX CPU (fastembed) or deterministic HashEmbedder for tests."""

from __future__ import annotations

import hashlib
import math
import os
import re
from typing import Protocol

EMBEDDING_DIM = 384
DEFAULT_MODEL_NAME = "BAAI/bge-small-en-v1.5"
_TOKEN_RE = re.compile(r"[a-z0-9]+")


class Embedder(Protocol):
    """Protocol returning unit-normalized 384-d float vectors."""

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashEmbedder:
    """Fast deterministic unit-normalized 384-d bag-of-tokens embedder for offline tests."""

    def __init__(self, dim: int = EMBEDDING_DIM) -> None:
        self._dim = dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self._dim
            tokens = _TOKEN_RE.findall(text.lower())
            if not tokens:
                vec[0] = 1.0
                vectors.append(vec)
                continue
            for tok in tokens:
                digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
                idx = int.from_bytes(digest[:4], "big") % self._dim
                sign = 1.0 if (digest[4] & 1) == 0 else -1.0
                vec[idx] += sign
            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 0.0:
                vec = [v / norm for v in vec]
            vectors.append(vec)
        return vectors


class LocalEmbedder:
    """ONNX CPU embedder backed by fastembed (BAAI/bge-small-en-v1.5, 384-d)."""

    def __init__(self, model_name: str = DEFAULT_MODEL_NAME) -> None:
        from fastembed import TextEmbedding

        self._model = TextEmbedding(model_name=model_name)

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        raw_vecs = list(self._model.embed(texts))
        out: list[list[float]] = []
        for arr in raw_vecs:
            vec = [float(x) for x in arr.tolist()]
            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 0.0:
                vec = [v / norm for v in vec]
            out.append(vec)
        return out


def get_default_embedder() -> Embedder:
    """Return HashEmbedder when NEXUS_TEST_EMBEDDER=1 or fastembed is absent."""
    if os.getenv("NEXUS_TEST_EMBEDDER", "0") == "1":
        return HashEmbedder(dim=EMBEDDING_DIM)
    try:
        import fastembed  # noqa: F401
    except ImportError:
        return HashEmbedder(dim=EMBEDDING_DIM)
    return LocalEmbedder()


def format_pgvector(vec: list[float]) -> str:
    """Format a float vector as a pgvector literal string."""
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"
