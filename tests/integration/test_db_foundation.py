"""Integration tests for pgvector halfvec(384), strict RLS, and atomic quota RPCs."""

from __future__ import annotations

import asyncio
import os
from uuid import uuid4

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from nexus.db.session import create_async_pool, tenant_transaction

ADMIN_DSN = os.getenv(
    "DATABASE_URL_ADMIN",
    "postgresql://nexus_admin:nexus_dev_pass@localhost:5432/nexus",
)
APP_DSN = os.getenv(
    "DATABASE_URL_POOLED",
    "postgresql://nexus_app:nexus_app_pass@localhost:5432/nexus",
)


def _pg_available() -> bool:
    try:
        with psycopg.connect(ADMIN_DSN, connect_timeout=2, prepare_threshold=None):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _pg_available(),
    reason="PostgreSQL database not reachable at DATABASE_URL_ADMIN",
)


async def test_halfvec_384_insert_and_cosine_query() -> None:
    tenant_id = uuid4()
    source_id = uuid4()
    vec_a = "[" + ",".join(["1"] + ["0"] * 383) + "]"
    vec_b = "[" + ",".join(["0", "1"] + ["0"] * 382) + "]"

    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, %s)",
            (tenant_id, f"hv-{tenant_id.hex[:8]}", "Halfvec Test"),
        )
        await conn.execute(
            """
            INSERT INTO sources (id, tenant_id, source_kind, canonical_url, title, content_hash)
            VALUES (%s, %s, 'MANUAL', %s, 'Halfvec Source', %s)
            """,
            (source_id, tenant_id, f"https://example.com/{source_id}", f"h-{source_id.hex}"),
        )
        await conn.execute(
            """
            INSERT INTO source_chunks
                (tenant_id, source_id, chunk_index, text_content, char_start, char_end, embedding)
            VALUES
                (%s, %s, 0, 'Chunk A', 0, 7, %s::halfvec(384)),
                (%s, %s, 1, 'Chunk B', 8, 15, %s::halfvec(384))
            """,
            (tenant_id, source_id, vec_a, tenant_id, source_id, vec_b),
        )
        cur = await conn.execute(
            """
            SELECT chunk_index, embedding <=> %s::halfvec(384) AS dist
            FROM source_chunks
            WHERE source_id = %s
            ORDER BY dist ASC
            """,
            (vec_a, source_id),
        )
        rows = await cur.fetchall()
        assert rows[0][0] == 0
        assert float(rows[0][1]) == pytest.approx(0.0, abs=1e-4)
        assert rows[1][0] == 1
        assert float(rows[1][1]) == pytest.approx(1.0, abs=1e-4)

        await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))
        await conn.commit()


async def test_rls_strict_cross_tenant_isolation_with_nexus_app() -> None:
    tenant_a = uuid4()
    tenant_b = uuid4()
    run_a, run_b = uuid4(), uuid4()
    src_a, src_b = uuid4(), uuid4()
    claim_a, claim_b = uuid4(), uuid4()

    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as admin:
        for tid, rid, sid, cid, label in (
            (tenant_a, run_a, src_a, claim_a, "a"),
            (tenant_b, run_b, src_b, claim_b, "b"),
        ):
            await admin.execute(
                "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, %s)",
                (tid, f"rls-{label}-{tid.hex[:8]}", f"Tenant {label.upper()}"),
            )
            await admin.execute(
                """
                INSERT INTO research_runs (id, tenant_id, query_text, priority_lane)
                VALUES (%s, %s, %s, 'P0_INTERACTIVE')
                """,
                (rid, tid, f"Query {label}"),
            )
            await admin.execute(
                """
                INSERT INTO sources (id, tenant_id, source_kind, canonical_url, title, content_hash)
                VALUES (%s, %s, 'MANUAL', %s, %s, %s)
                """,
                (sid, tid, f"https://example.com/{sid}", f"Source {label}", f"hash-{sid.hex}"),
            )
            await admin.execute(
                """
                INSERT INTO claims (id, tenant_id, statement, extracted_by_family)
                VALUES (%s, %s, %s, 'deepseek')
                """,
                (cid, tid, f"Claim statement for tenant {label}"),
            )
        await admin.commit()

    pool: AsyncConnectionPool[psycopg.AsyncConnection[object]] = create_async_pool(
        APP_DSN,
        min_size=1,
        max_size=4,
    )
    await pool.open()
    try:
        # Tenant A sees strictly Tenant A rows across all three tables.
        async with tenant_transaction(pool, tenant_a) as conn:
            for table, expected_id in (
                ("research_runs", run_a),
                ("sources", src_a),
                ("claims", claim_a),
            ):
                cur = await conn.execute(f"SELECT id FROM {table}")
                ids = {row[0] for row in await cur.fetchall()}
                assert expected_id in ids
                assert ids == {expected_id}

        # Unset app.tenant_id returns 0 rows.
        async with pool.connection() as conn:
            for table in ("research_runs", "sources", "claims"):
                cur = await conn.execute(f"SELECT count(*) FROM {table}")
                count = (await cur.fetchone())[0]
                assert count == 0
    finally:
        await pool.close()
        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
            await conn.execute("DELETE FROM tenants WHERE id IN (%s, %s)", (tenant_a, tenant_b))
            await conn.commit()


async def test_atomic_quota_rpcs_concurrency_wfq_retry_and_reconcile() -> None:
    pkey = f"test:bucket:{uuid4().hex[:8]}"
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as admin:
        await admin.execute(
            """
            INSERT INTO provider_buckets (
                provider_key, model_family, model_slug,
                rpm_limit, rpm_burst, rpm_tokens_avail,
                tpm_limit, tpm_tokens_avail,
                rpd_limit, rpd_used, retry_calls_used,
                media_sec_limit, media_sec_used,
                inflight_count, max_concurrency,
                circuit_state, is_disabled
            ) VALUES (
                %s, 'deepseek', 'test-model',
                12, 3, 3.0,
                100000, 100000.0,
                100, 0, 0,
                0, 0,
                0, 2,
                'CLOSED', FALSE
            )
            """,
            (pkey,),
        )
        await admin.commit()

    pool = create_async_pool(APP_DSN, min_size=2, max_size=10)
    await pool.open()
    try:
        async def _try_reserve(lane: str = "P0_INTERACTIVE", is_retry: bool = False):
            async with pool.connection() as conn, conn.transaction():
                cur = await conn.execute(
                    "SELECT granted, retry_after_sec, reason "
                    "FROM reserve_provider_quota(%s, %s, %s, %s, %s)",
                    (pkey, lane, 100, 0, is_retry),
                )
                return await cur.fetchone()

        # 1) 10 concurrent reservations: max_concurrency=2 caps granted at 2 (zero overshoot).
        results = await asyncio.gather(*[_try_reserve() for _ in range(10)])
        granted_count = sum(1 for row in results if row[0])
        assert granted_count == 2

        # Reconcile both in-flight calls and verify inflight_count returns to 0.
        async with pool.connection() as conn, conn.transaction():
            for _ in range(2):
                await conn.execute(
                    "SELECT reconcile_provider_quota(%s, %s, %s, NULL)",
                    (pkey, 100, 80),
                )
            cur = await conn.execute(
                "SELECT inflight_count FROM provider_buckets WHERE provider_key = %s",
                (pkey,),
            )
            assert (await cur.fetchone())[0] == 0

        # 2) WFQ floor: at 55% daily usage, P3_ANTICIPATE_BG denied, P0_INTERACTIVE granted.
        async with await psycopg.AsyncConnection.connect(
            ADMIN_DSN, prepare_threshold=None
        ) as admin:
            await admin.execute(
                """
                UPDATE provider_buckets
                SET rpd_used = 55, rpm_tokens_avail = 3.0, tpm_tokens_avail = 100000.0
                WHERE provider_key = %s
                """,
                (pkey,),
            )
            await admin.commit()

        p3_res = await _try_reserve(lane="P3_ANTICIPATE_BG")
        assert p3_res[0] is False
        assert p3_res[2] == "WFQ_DAILY_FLOOR_EXCEEDED"

        p0_res = await _try_reserve(lane="P0_INTERACTIVE")
        assert p0_res[0] is True
        assert p0_res[2] == "GRANTED"

        # 3) Retry cap: at 10% of rpd_limit=100 (10 retries used), retry denied.
        async with await psycopg.AsyncConnection.connect(
            ADMIN_DSN, prepare_threshold=None
        ) as admin:
            await admin.execute(
                """
                UPDATE provider_buckets
                SET inflight_count = 0, retry_calls_used = 10,
                    rpm_tokens_avail = 3.0, tpm_tokens_avail = 100000.0
                WHERE provider_key = %s
                """,
                (pkey,),
            )
            await admin.commit()

        retry_res = await _try_reserve(lane="P0_INTERACTIVE", is_retry=True)
        assert retry_res[0] is False
        assert retry_res[2] == "RETRY_CAP_EXCEEDED"
    finally:
        await pool.close()
        async with await psycopg.AsyncConnection.connect(
            ADMIN_DSN, prepare_threshold=None
        ) as admin:
            await admin.execute("DELETE FROM provider_buckets WHERE provider_key = %s", (pkey,))
            await admin.commit()
