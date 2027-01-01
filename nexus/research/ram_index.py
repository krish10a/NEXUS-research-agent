"""Zero-truncation in-memory BM25 evidence index owned per ephemeral chat session."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "that", "this", "with", "from", "are", "was", "were",
        "have", "has", "had", "not", "but", "you", "your", "can", "will", "just",
        "into", "about", "what", "when", "where", "who", "how", "why", "all", "its",
    }
)


def _tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(text.lower()) if len(t) > 1 and t not in _STOPWORDS]


@dataclass
class IndexedSourceDoc:
    """Full cleaned document indexed into RAM for a chat session."""

    source_id: str
    url: str
    title: str
    platform: str
    domain: str
    full_text: str
    read_mode: str = "full_page"
    published_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class IndexedChunk:
    """Single overlapping passage stored inside SessionEvidenceIndex."""

    chunk_id: str
    source_id: str
    url: str
    title: str
    platform: str
    domain: str
    read_mode: str
    section_label: str
    text: str
    tokens: list[str]
    tf: Counter[str]


class SessionEvidenceIndex:
    """Ephemeral RAM-only BM25 index allowing zero-truncation cross-questioning."""

    def __init__(self, *, chunk_words: int = 350, overlap_words: int = 60) -> None:
        self._chunk_words = chunk_words
        self._overlap_words = overlap_words
        self.sources: dict[str, IndexedSourceDoc] = {}
        self.chunks: list[IndexedChunk] = []
        self._df: Counter[str] = Counter()
        self._total_tokens: int = 0

    @property
    def source_count(self) -> int:
        return len(self.sources)

    @property
    def chunk_count(self) -> int:
        return len(self.chunks)

    def platform_counts(self) -> dict[str, int]:
        counts: Counter[str] = Counter(doc.platform for doc in self.sources.values())
        return dict(counts)

    def add_source(self, doc: IndexedSourceDoc) -> int:
        """Split full_text into overlapping word chunks and index for instant BM25 retrieval."""
        if doc.url in self.sources:
            return 0
        self.sources[doc.url] = doc
        words = doc.full_text.split()
        if not words:
            return 0

        added = 0
        step = max(50, self._chunk_words - self._overlap_words)
        for idx, start in enumerate(range(0, len(words), step)):
            slice_words = words[start : start + self._chunk_words]
            if not slice_words:
                break
            chunk_text = " ".join(slice_words)
            toks = _tokenize(f"{doc.title} {chunk_text}")
            tf = Counter(toks)
            for tok in tf:
                self._df[tok] += 1
            self._total_tokens += len(toks)
            self.chunks.append(
                IndexedChunk(
                    chunk_id=f"{doc.source_id}:{idx}",
                    source_id=doc.source_id,
                    url=doc.url,
                    title=doc.title,
                    platform=doc.platform,
                    domain=doc.domain,
                    read_mode=doc.read_mode,
                    section_label=f"part {idx + 1}",
                    text=chunk_text,
                    tokens=toks,
                    tf=tf,
                )
            )
            added += 1
            if start + self._chunk_words >= len(words):
                break
        return added

    def retrieve_for_angle(
        self,
        query: str,
        *,
        top_k: int = 12,
        diversity_per_source: int = 3,
    ) -> list[IndexedChunk]:
        """Return top-K highest-scoring BM25 chunks with per-source diversity capping."""
        if not self.chunks:
            return []
        q_tokens = _tokenize(query)
        if not q_tokens:
            return self.chunks[:top_k]

        n_docs = len(self.chunks)
        avg_dl = (self._total_tokens / n_docs) if n_docs else 1.0
        k1 = 1.5
        b = 0.75

        scored: list[tuple[float, IndexedChunk]] = []
        for ch in self.chunks:
            dl = len(ch.tokens)
            score = 0.0
            for qt in q_tokens:
                freq = ch.tf.get(qt, 0)
                if freq == 0:
                    continue
                df = self._df.get(qt, 1)
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                denom = freq + k1 * (1.0 - b + b * (dl / max(1.0, avg_dl)))
                score += idf * ((freq * (k1 + 1.0)) / denom)
            if score > 0.0:
                scored.append((score, ch))

        if not scored:
            return self.chunks[:top_k]

        scored.sort(key=lambda pair: pair[0], reverse=True)
        out: list[IndexedChunk] = []
        per_src: Counter[str] = Counter()
        for _, ch in scored:
            if per_src[ch.source_id] >= diversity_per_source:
                continue
            out.append(ch)
            per_src[ch.source_id] += 1
            if len(out) >= top_k:
                break
        return out
