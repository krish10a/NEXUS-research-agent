"""Local ONNX cross-encoder reranker with deterministic lexical fallback for tests."""

from __future__ import annotations

import os
import re
from typing import Protocol

DEFAULT_RERANKER_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"
_TOKEN_RE = re.compile(r"[a-z0-9]+")


class Reranker(Protocol):
    """Protocol returning relevance scores aligned with input passages."""

    def score(self, query: str, passages: list[str]) -> list[float]: ...


class TestReranker:
    """Fast deterministic lexical-overlap reranker for offline/unit tests."""

    def score(self, query: str, passages: list[str]) -> list[float]:
        q_tokens = set(_TOKEN_RE.findall(query.lower()))
        if not q_tokens:
            return [0.0 for _ in passages]
        scores: list[float] = []
        for p in passages:
            p_tokens = set(_TOKEN_RE.findall(p.lower()))
            overlap = len(q_tokens & p_tokens)
            scores.append(overlap / len(q_tokens))
        return scores


class LocalReranker:
    """ONNX CPU cross-encoder reranker backed by fastembed."""

    def __init__(self, model_name: str = DEFAULT_RERANKER_MODEL) -> None:
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        self._model = TextCrossEncoder(model_name=model_name)

    def score(self, query: str, passages: list[str]) -> list[float]:
        if not passages:
            return []
        return [float(s) for s in self._model.rerank(query, passages)]


def get_default_reranker() -> Reranker:
    """Return TestReranker when NEXUS_TEST_EMBEDDER=1 or fastembed is absent."""
    if os.getenv("NEXUS_TEST_EMBEDDER", "0") == "1":
        return TestReranker()
    try:
        import fastembed  # noqa: F401
    except ImportError:
        return TestReranker()
    return LocalReranker()
