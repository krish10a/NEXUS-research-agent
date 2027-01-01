"""End-to-end FastAPI integration tests enforcing auth, API RLS isolation, and ops DLQ."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import psycopg
import pytest

from nexus.api.main import create_app
from nexus.config import load_models_config
from nexus.control_plane.dag import TaskSpec, create_run, enqueue_dag
from nexus.db.session import create_async_pool, tenant_transaction
from nexus.gateway.quota import sync_provider_buckets
from nexus.ingest.connectors.base import ConnectorItem
from nexus.retrieval.embedder import HashEmbedder
from nexus.workers.observe_pipeline import ingest_connector_items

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


async def test_api_auth_rls_fast_query_as_of_and_dlq_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid_a = uuid4()
    tid_b = uuid4()
    tok_a = f"tok-a-{uuid4().hex[:8]}"
    tok_b = f"tok-b-{uuid4().hex[:8]}"

    monkeypatch.setenv("NEXUS_API_KEYS_JSON", json.dumps({tok_a: str(tid_a), tok_b: str(tid_b)}))
    monkeypatch.setenv("NEXUS_TEST_EMBEDDER", "1")

    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, 'TA'), (%s, %s, 'TB')",
            (tid_a, f"apia-{tid_a.hex[:8]}", tid_b, f"apib-{tid_b.hex[:8]}"),
        )
        await conn.commit()

    pool = create_async_pool(APP_DSN, min_size=1, max_size=6)
    await pool.open()
    admin_pool = create_async_pool(ADMIN_DSN, min_size=1, max_size=2)
    await admin_pool.open()
    try:
        await sync_provider_buckets(admin_pool, load_models_config())
        app = create_app(pool=pool)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Unauthenticated request -> 401.
            r_unauth = await client.get("/api/v1/runs")
            assert r_unauth.status_code == 401

            # Seed Tenant A source, claim, and DLQ task.
            await ingest_connector_items(
                pool,
                tid_a,
                [
                    ConnectorItem(
                        source_kind="ARXIV",
                        external_id="api-src-a",
                        url="https://arxiv.org/abs/2606.12345",
                        title="Fast Path Vector Search",
                        text=(
                            "Hybrid RRF retrieval combines halfvec cosine search "
                            "with tsvector FTS."
                        ),
                        origin_org="arXiv",
                        authority_tier=1,
                    )
                ],
                embedder=HashEmbedder(),
            )
            async with tenant_transaction(pool, tid_a) as conn:
                await conn.execute(
                    """
                    INSERT INTO claims (tenant_id, statement, epistemic_status, extracted_by_family)
                    VALUES (%s, 'Hybrid RRF improves recall.', 'SOURCE_ATTRIBUTED', 'deepseek')
                    """,
                    (tid_a,),
                )

            run_id = await create_run(pool, tid_a, "INVESTIGATE", "Tenant A run")
            keys = await enqueue_dag(
                pool, tid_a, run_id, [TaskSpec("dlq_task", "W3_EXTRACTOR", dag_depth=0)], []
            )
            dlq_id = keys["dlq_task"]
            async with tenant_transaction(pool, tid_a) as conn:
                await conn.execute(
                    "UPDATE dag_tasks SET status = 'DEAD_LETTER', "
                    "error_detail = 'boom' WHERE id = %s",
                    (dlq_id,),
                )

            h_a = {"X-NEXUS-KEY": tok_a}
            h_b = {"X-NEXUS-KEY": tok_b}

            # Tenant A sees its data; Tenant B sees 0 rows everywhere (API RLS).
            assert len((await client.get("/api/v1/runs", headers=h_a)).json()["runs"]) == 1
            assert len((await client.get("/api/v1/runs", headers=h_b)).json()["runs"]) == 0
            assert len((await client.get("/api/v1/claims", headers=h_a)).json()["claims"]) == 1
            assert len((await client.get("/api/v1/claims", headers=h_b)).json()["claims"]) == 0
            assert len((await client.get("/api/v1/sources", headers=h_a)).json()["sources"]) == 1
            assert len((await client.get("/api/v1/sources", headers=h_b)).json()["sources"]) == 0

            # Fast-Path query works for Tenant A, empty for Tenant B.
            fa = await client.post(
                "/api/v1/query/fast",
                json={"query": "halfvec RRF retrieval", "rerank": True},
                headers=h_a,
            )
            assert fa.status_code == 200
            assert len(fa.json()["chunks"]) >= 1

            fb = await client.post(
                "/api/v1/query/fast",
                json={"query": "halfvec RRF retrieval", "rerank": True},
                headers=h_b,
            )
            assert fb.status_code == 200
            assert len(fb.json()["chunks"]) == 0

            # Historical as_of query works.
            future = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
            as_of_res = await client.get(f"/api/v1/claims?as_of={future}", headers=h_a)
            assert as_of_res.status_code == 200
            assert len(as_of_res.json()["claims"]) == 1

            # Ops health & DLQ replay.
            ops = await client.get("/api/v1/ops/health", headers=h_a)
            assert ops.status_code == 200
            assert ops.json()["db_size_mb"] >= 0
            assert len(ops.json()["dead_letter_tasks"]) == 1

            replay = await client.post(f"/api/v1/ops/dlq/{dlq_id}/replay", headers=h_a)
            assert replay.status_code == 200
            assert replay.json()["status"] == "PENDING"
    finally:
        await pool.close()
        await admin_pool.close()
        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
            await conn.execute("DELETE FROM tenants WHERE id IN (%s, %s)", (tid_a, tid_b))
            await conn.commit()
