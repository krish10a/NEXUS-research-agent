"""Hybrid retrieval: SQL RRF (halfvec + FTS) with automatic pure-FTS/trigram fallback."""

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
    """Single fused search result enriched with source metadata."""

    chunk_id: UUID
    source_id: UUID
    text_content: str
    section_path: str
    rrf_score: float
    vec_rank: int | None
    fts_rank: int | None
    rerank_score: float | None = None
    source_title: str = ""
    source_url: str = ""
    root_domain: str = ""
    source_type: str = ""
    published_at: str | None = None


async def lexical_search(
    pool: Pool,
    tenant_id: UUID | str,
    query_text: str,
    *,
    top_k: int = 10,
) -> list[HybridSearchHit]:
    """Pure Postgres FTS + pg_trgm title similarity + ILIKE search (safe without ONNX)."""
    tid = UUID(str(tenant_id))
    pattern = f"%{query_text.strip()}%"

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            SELECT
                sc.id,
                sc.source_id,
                sc.text_content,
                sc.section_path,
                (
                    COALESCE(ts_rank_cd(sc.tsv, websearch_to_tsquery('english', %s)), 0.0) * 2.0
                    + COALESCE(similarity(s.title, %s), 0.0) * 3.0
                    + CASE WHEN s.title ILIKE %s THEN 5.0 ELSE 0.0 END
                    + CASE WHEN sc.text_content ILIKE %s THEN 1.0 ELSE 0.0 END
                ) AS lex_score,
                s.title,
                s.canonical_url,
                COALESCE(s.root_domain, ''),
                s.source_kind,
                s.published_at
            FROM source_chunks sc
            JOIN sources s ON s.id = sc.source_id
            WHERE sc.tsv @@ websearch_to_tsquery('english', %s)
               OR s.title ILIKE %s
               OR sc.text_content ILIKE %s
               OR similarity(s.title, %s) > 0.25
            ORDER BY lex_score DESC, s.ingested_at DESC
            LIMIT %s
            """,
            (
                query_text,
                query_text,
                pattern,
                pattern,
                query_text,
                pattern,
                pattern,
                query_text,
                top_k,
            ),
        )
        rows = await cur.fetchall()
        return [
            HybridSearchHit(
                chunk_id=UUID(str(r[0])),
                source_id=UUID(str(r[1])),
                text_content=str(r[2]),
                section_path=str(r[3] or ""),
                rrf_score=float(r[4]),
                vec_rank=None,
                fts_rank=idx + 1,
                source_title=str(r[5] or ""),
                source_url=str(r[6] or ""),
                root_domain=str(r[7] or ""),
                source_type=str(r[8] or ""),
                published_at=r[9].isoformat() if r[9] else None,
            )
            for idx, r in enumerate(rows)
        ]


async def hybrid_search(
    pool: Pool,
    tenant_id: UUID | str,
    query_text: str,
    query_embedding: list[float] | None,
    *,
    top_k: int = 10,
    candidate_limit: int = 40,
    rrf_k: int = 60,
    rerank: bool = False,
    rerank_pool: int = 25,
    reranker: Reranker | None = None,
    lexical_only: bool = False,
) -> list[HybridSearchHit]:
    """Run SQL RRF over vector + FTS, or pure lexical FTS/trigram when lexical_only=True."""
    if lexical_only or query_embedding is None:
        return await lexical_search(pool, tenant_id, query_text, top_k=top_k)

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
            SELECT c.id, c.source_id, c.text_content, c.section_path,
                   c.rrf_score, c.vec_rank, c.fts_rank,
                   s.title, s.canonical_url, COALESCE(s.root_domain, ''),
                   s.source_kind, s.published_at
            FROM combined c
            JOIN sources s ON s.id = c.source_id
            ORDER BY c.rrf_score DESC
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
                source_title=str(r[7] or ""),
                source_url=str(r[8] or ""),
                root_domain=str(r[9] or ""),
                source_type=str(r[10] or ""),
                published_at=r[11].isoformat() if r[11] else None,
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
                source_title=h.source_title,
                source_url=h.source_url,
                root_domain=h.root_domain,
                source_type=h.source_type,
                published_at=h.published_at,
            )
            for h, sc in zip(hits, scores, strict=True)
        ]
        scored.sort(key=lambda item: (item.rerank_score or 0.0, item.rrf_score), reverse=True)
        return scored[:top_k]

    return hits[:top_k]
