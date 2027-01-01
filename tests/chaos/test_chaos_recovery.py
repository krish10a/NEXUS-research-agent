"""Chaos recovery suite: 20-task, 3-depth DAG with crashes, 429s, 500s, and outages."""

from __future__ import annotations

import os
from uuid import uuid4

import psycopg
import pytest

from nexus.config import load_models_config
from nexus.control_plane.dag import EdgeSpec, TaskSpec, create_run, enqueue_dag
from nexus.control_plane.leases import ClaimedTask, claim_next_task, reap_expired_leases
from nexus.control_plane.runner import HandlerRegistry, run_worker_slice
from nexus.db.session import create_async_pool, tenant_transaction
from nexus.gateway.adapters.fake import FakeProviderAdapter
from nexus.gateway.quota import sync_provider_buckets
from nexus.gateway.service import InferenceGateway
from nexus.schemas.core import GatewayRequest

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


async def test_chaos_20_task_dag_crashes_rate_limits_and_outage() -> None:
    tid = uuid4()
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, %s)",
            (tid, f"ch-{tid.hex[:8]}", "Chaos Test"),
        )
        await conn.commit()

    pool = create_async_pool(APP_DSN, min_size=2, max_size=10)
    await pool.open()
    admin_pool = create_async_pool(ADMIN_DSN, min_size=1, max_size=2)
    await admin_pool.open()

    try:
        cfg = load_models_config()
        await sync_provider_buckets(admin_pool, cfg)
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                """
                UPDATE provider_buckets
                SET rpm_limit = 600, rpm_max_aimd = 600, rpm_burst = 20, rpm_tokens_avail = 20,
                    tpm_limit = 1000000, tpm_tokens_avail = 1000000,
                    rpd_limit = 5000, rpd_used = 0, retry_calls_used = 0,
                    inflight_count = 0, max_concurrency = 2,
                    circuit_state = 'CLOSED', is_disabled = FALSE,
                    cooldown_until = NULL, consec_failures = 0, open_trip_count = 0
                """
            )

        fake = FakeProviderAdapter(default_response='{"ok": true}')
        # Inject burst 429s and 500s on primary extraction provider.
        for _ in range(3):
            fake.queue_rate_limit(retry_after_sec=0.1, provider_key="nim:glm_flash")
        for _ in range(2):
            fake.queue_server_error(500, provider_key="nim:glm_flash")

        gw = InferenceGateway(pool, cfg, {k: fake for k in cfg.providers})

        # Build 20-task, 3-depth DAG: 10 Tier-0 (d=0), 8 LLM (d=1), 2 synth (d=2).
        run_id = await create_run(pool, tid, "CHAOS", "chaos-run", max_tasks=25, max_depth=3)
        tasks: list[TaskSpec] = []
        edges: list[EdgeSpec] = []

        for i in range(10):
            tasks.append(TaskSpec(f"tier0_{i}", "TIER0", dag_depth=0, max_attempts=6))
        for i in range(8):
            tasks.append(TaskSpec(f"llm_{i}", "LLM", dag_depth=1, max_attempts=6))
            edges.append(EdgeSpec(f"tier0_{i}", f"llm_{i}"))
        for i in range(2):
            tasks.append(TaskSpec(f"synth_{i}", "LLM", dag_depth=2, max_attempts=6))
            edges.append(EdgeSpec(f"llm_{i}", f"synth_{i}"))

        await enqueue_dag(pool, tid, run_id, tasks, edges)

        # Simulate total cloud outage window (0 RPM) + 10 mid-run worker crashes.
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE provider_buckets SET circuit_state = 'OPEN', "
                "cooldown_until = clock_timestamp() + interval '10 minutes'"
            )

        # 10 crashed worker leases (claimed, expired, never committed).
        for i in range(10):
            c = await claim_next_task(pool, tid, f"crashed-worker-{i}", lease_sec=1)
            if c is None:
                break
            async with tenant_transaction(pool, tid) as conn:
                await conn.execute(
                    "UPDATE dag_tasks SET lease_expires_at = "
                    "clock_timestamp() - interval '5 seconds' WHERE id = %s",
                    (c.id,),
                )
        reaped = await reap_expired_leases(pool, tid)
        assert reaped == 10
        async with tenant_transaction(pool, tid) as conn:
            await conn.execute(
                "UPDATE dag_tasks SET not_before = clock_timestamp() - interval '1 second'"
            )

        registry = HandlerRegistry()

        async def _tier0_handler(task: ClaimedTask) -> tuple[str, dict]:
            return "TIER0_OUT", {"task_key": task.task_key}

        async def _llm_handler(task: ClaimedTask) -> tuple[str, dict]:
            resp = await gw.invoke(
                GatewayRequest(
                    tenant_id=tid,
                    run_id=task.run_id,
                    task_id=task.id,
                    task_class="batch_extract",
                    prompt=f"Process {task.task_key}",
                    est_tokens=64,
                )
            )
            return "LLM_OUT", {"task_key": task.task_key, "provider": resp.provider_key}

        registry.register("TIER0", _tier0_handler)
        registry.register("LLM", _llm_handler)

        # During total cloud outage, Tier-0 finishes cleanly while LLM tasks defer.
        await run_worker_slice(pool, tid, registry, worker_id="w-outage", local_concurrency=3)
        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute(
                "SELECT COUNT(*) FROM dag_tasks WHERE task_class = 'TIER0' AND status = 'COMPLETED'"
            )
            assert int((await cur.fetchone())[0]) == 10

        # Restore cloud providers and clear deferred not_before timers.
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                """
                UPDATE provider_buckets
                SET circuit_state = 'CLOSED', cooldown_until = NULL,
                    rpm_tokens_avail = rpm_burst, tpm_tokens_avail = tpm_limit
                """
            )
        for _ in range(10):
            async with tenant_transaction(pool, tid) as conn:
                await conn.execute(
                    "UPDATE dag_tasks SET not_before = clock_timestamp() - interval '1 second' "
                    "WHERE status IN ('WAITING_QUOTA', 'RETRY_SCHEDULED')"
                )
            await run_worker_slice(pool, tid, registry, worker_id="w-recover", local_concurrency=2)
            async with tenant_transaction(pool, tid) as conn:
                cur = await conn.execute(
                    "SELECT COUNT(*) FROM dag_tasks WHERE status = 'COMPLETED'"
                )
                if int((await cur.fetchone())[0]) == 20:
                    break

        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute(
                "SELECT status, COUNT(*) FROM dag_tasks GROUP BY status"
            )
            counts = {str(r[0]): int(r[1]) for r in await cur.fetchall()}
            assert counts.get("COMPLETED") == 20

            acur = await conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT task_id) FROM artifacts"
            )
            total_art, distinct_tasks = await acur.fetchone()
            assert total_art == distinct_tasks == 20

        assert fake.peak_inflight <= 2
    finally:
        await pool.close()
        await admin_pool.close()
        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tid,))
            await conn.commit()
