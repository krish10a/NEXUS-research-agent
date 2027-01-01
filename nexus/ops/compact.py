"""Database storage compaction preserving durable sources and claims."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def get_db_size_mb(pool: Pool) -> float:
    """Return current PostgreSQL database size in MiB."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT pg_database_size(current_database())")
        size_bytes = int((await cur.fetchone())[0])
    return round(size_bytes / (1024 * 1024), 3)


async def run_compaction(
    pool: Pool,
    *,
    aggressive: bool = False,
    chunk_prune_threshold_mb: float = 850.0,
) -> dict[str, Any]:
    """Prune expired caches, old events/ledger, and optionally low-authority unlinked chunks.

    NEVER deletes sources or claims.
    """
    before_mb = await get_db_size_mb(pool)
    event_days = 7 if aggressive else 14

    async with pool.connection() as conn, conn.transaction():
        c1 = await conn.execute(
            """
            DELETE FROM inference_cache
            WHERE expires_at IS NOT NULL AND expires_at <= clock_timestamp()
            """
        )
        expired_cache_deleted = c1.rowcount or 0

        c2 = await conn.execute(
            """
            DELETE FROM execution_events
            WHERE created_at < clock_timestamp() - make_interval(days => %s)
            """,
            (event_days,),
        )
        events_deleted = c2.rowcount or 0

        c3 = await conn.execute(
            """
            DELETE FROM inference_ledger
            WHERE created_at < clock_timestamp() - interval '90 days'
            """
        )
        ledger_deleted = c3.rowcount or 0

        chunks_deleted = 0
        if aggressive or before_mb >= chunk_prune_threshold_mb:
            c4 = await conn.execute(
                """
                DELETE FROM source_chunks sc
                USING sources s
                WHERE sc.source_id = s.id
                  AND s.authority_tier >= 4
                  AND sc.created_at < clock_timestamp() - interval '90 days'
                  AND NOT EXISTS (
                      SELECT 1 FROM claim_evidence ce WHERE ce.chunk_id = sc.id
                  )
                """
            )
            chunks_deleted = c4.rowcount or 0

    after_mb = await get_db_size_mb(pool)
    return {
        "before_mb": before_mb,
        "after_mb": after_mb,
        "aggressive": aggressive,
        "deleted": {
            "inference_cache": expired_cache_deleted,
            "execution_events": events_deleted,
            "inference_ledger": ledger_deleted,
            "source_chunks": chunks_deleted,
        },
    }
