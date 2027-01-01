"""Hybrid retrieval using SQL Reciprocal Rank Fusion (k=60) + optional local reranking."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.db.session import tenant_transaction
from nexus.retrieval.embedder import format_pgvector
from nexus.retrieval.reranker import Reranker, get_default_reranker

Pool = AsyncConnectionPool[AsyncConnection[Any]]


@dataclass(frozen=True)
class HybridSearchHit:
    """Single fused search result returned by hybrid_search."""

    chunk_id: UUID
    source_id: UUID
    text_content: str
    section_path: str
    rrf_score: float
    vec_rank: int | None
    fts_rank: int | None
    rerank_score: float | None = None


async def hybrid_search(
    pool: Pool,
    tenant_id: UUID | str,
    query_text: str,
    query_embedding: list[float],
    *,
    top_k: int = 10,
    candidate_limit: int = 40,
    rrf_k: int = 60,
    rerank: bool = False,
    rerank_pool: int = 25,
    reranker: Reranker | None = None,
) -> list[HybridSearchHit]:
    """Run SQL Reciprocal Rank Fusion over top-40 vector + top-40 FTS, optionally reranking."""
    tid = UUID(str(tenant_id))
    vec_lit = format_pgvector(query_embedding)
    fetch_limit = max(top_k, rerank_pool) if rerank else top_k

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            WITH vec_hits AS (
                SELECT id, source_id, text_content, section_path,
                       ROW_NUMBER() OVER (ORDER BY embedding <=> %s::halfvec(384) ASC) AS rnk
                FROM source_chunks
                WHERE embedding IS NOT NULL
                ORDER BY embedding <=> %s::halfvec(384) ASC
                LIMIT %s
            ),
            fts_hits AS (
                SELECT id, source_id, text_content, section_path,
                       ROW_NUMBER() OVER (
                           ORDER BY ts_rank_cd(tsv, websearch_to_tsquery('english', %s)) DESC
                       ) AS rnk
                FROM source_chunks
                WHERE tsv @@ websearch_to_tsquery('english', %s)
                LIMIT %s
            ),
            combined AS (
                SELECT
                    COALESCE(v.id, f.id) AS id,
                    COALESCE(v.source_id, f.source_id) AS source_id,
                    COALESCE(v.text_content, f.text_content) AS text_content,
                    COALESCE(v.section_path, f.section_path) AS section_path,
                    v.rnk AS vec_rank,
                    f.rnk AS fts_rank,
                    COALESCE(1.0 / (%s + v.rnk), 0.0)
                        + COALESCE(1.0 / (%s + f.rnk), 0.0) AS rrf_score
                FROM vec_hits v
                FULL OUTER JOIN fts_hits f ON v.id = f.id
            )
            SELECT id, source_id, text_content, section_path, rrf_score, vec_rank, fts_rank
            FROM combined
            ORDER BY rrf_score DESC
            LIMIT %s
            """,
            (
                vec_lit,
                vec_lit,
                candidate_limit,
                query_text,
                query_text,
                candidate_limit,
                rrf_k,
                rrf_k,
                fetch_limit,
            ),
        )
        rows = await cur.fetchall()
        hits = [
            HybridSearchHit(
                chunk_id=UUID(str(r[0])),
                source_id=UUID(str(r[1])),
                text_content=str(r[2]),
                section_path=str(r[3] or ""),
                rrf_score=float(r[4]),
                vec_rank=int(r[5]) if r[5] is not None else None,
                fts_rank=int(r[6]) if r[6] is not None else None,
            )
            for r in rows
        ]

    if rerank and hits:
        rr = reranker or get_default_reranker()
        scores = rr.score(query_text, [h.text_content for h in hits])
        scored = [
            HybridSearchHit(
                chunk_id=h.chunk_id,
                source_id=h.source_id,
                text_content=h.text_content,
                section_path=h.section_path,
                rrf_score=h.rrf_score,
                vec_rank=h.vec_rank,
                fts_rank=h.fts_rank,
                rerank_score=float(sc),
            )
            for h, sc in zip(hits, scores, strict=True)
        ]
        scored.sort(key=lambda item: (item.rerank_score or 0.0, item.rrf_score), reverse=True)
        return scored[:top_k]

    return hits[:top_k]
