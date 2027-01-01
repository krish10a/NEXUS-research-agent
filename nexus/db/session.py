"""Async PostgreSQL connection pool and tenant-scoped transaction helpers.

Compatible with Neon PgBouncer transaction pooling (prepare_threshold=None).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool


def create_async_pool(
    dsn: str,
    *,
    min_size: int = 1,
    max_size: int = 10,
    open_pool: bool = False,
) -> AsyncConnectionPool[AsyncConnection[Any]]:
    """Create a psycopg 3 async pool with prepared statements disabled for PgBouncer."""
    return AsyncConnectionPool(
        conninfo=dsn,
        min_size=min_size,
        max_size=max_size,
        open=open_pool,
        kwargs={
            "prepare_threshold": None,
            "autocommit": False,
        },
    )


@asynccontextmanager
async def tenant_transaction(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tenant_id: UUID | str,
) -> AsyncIterator[AsyncConnection[Any]]:
    """Open a transaction scoped to a single tenant via SET LOCAL app.tenant_id."""
    tenant_str = str(UUID(str(tenant_id)))
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "SELECT set_config('app.tenant_id', %s, true)",
            (tenant_str,),
        )
        yield conn
