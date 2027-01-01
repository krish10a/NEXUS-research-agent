"""Integration tests for the deterministic M1 Control Plane DAG & leases."""

from __future__ import annotations

import os
from uuid import uuid4

import psycopg
import pytest

from nexus.control_plane.dag import (
    DAGValidationError,
    EdgeSpec,
    TaskSpec,
    cancel_run,
    create_run,
    enqueue_dag,
    promote_ready_tasks,
    reconcile_run_status,
)
from nexus.control_plane.leases import (
    claim_next_task,
    commit_task_success,
    defer_task_quota,
    heartbeat_task,
    reap_expired_leases,
    release_task_retry,
)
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


async def _make_tenant() -> tuple[object, object]:
    tid = uuid4()
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, %s)",
            (tid, f"cp-{tid.hex[:8]}", "CP Test"),
        )
        await conn.commit()
    return tid, create_async_pool(APP_DSN, min_size=1, max_size=5)


async def _drop_tenant(tid: object, pool: object) -> None:
    await pool.close()  # type: ignore[attr-defined]
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute("DELETE FROM tenants WHERE id = %s", (tid,))
        await conn.commit()


async def test_dag_rejects_depth_cycle_backward_and_budget() -> None:
    tid, pool = await _make_tenant()
    await pool.open()
    try:
        run_id = await create_run(pool, tid, "TEST", "validation", max_tasks=3, max_depth=3)

        # Depth 4 rejected.
        with pytest.raises(DAGValidationError):
            await enqueue_dag(
                pool, tid, run_id, [TaskSpec("d4", "T", dag_depth=4)], []
            )

        # Backward / same-depth edge rejected.
        with pytest.raises(DAGValidationError):
            await enqueue_dag(
                pool,
                tid,
                run_id,
                [TaskSpec("a", "T", dag_depth=1), TaskSpec("b", "T", dag_depth=0)],
                [EdgeSpec("a", "b")],
            )

        # Self-cycle rejected.
        with pytest.raises(DAGValidationError):
            await enqueue_dag(
                pool,
                tid,
                run_id,
                [TaskSpec("self", "T", dag_depth=0)],
                [EdgeSpec("self", "self")],
            )

        # Over max_tasks rejected.
        with pytest.raises(DAGValidationError):
            await enqueue_dag(
                pool,
                tid,
                run_id,
                [TaskSpec(f"t{i}", "T", dag_depth=0) for i in range(4)],
                [],
            )
    finally:
        await _drop_tenant(tid, pool)


async def test_dependency_promotion_and_allow_partial() -> None:
    tid, pool = await _make_tenant()
    await pool.open()
    try:
        run_id = await create_run(pool, tid, "TEST", "deps", max_tasks=10, max_depth=3)
        keys = await enqueue_dag(
            pool,
            tid,
            run_id,
            [
                TaskSpec("root_ok", "T", dag_depth=0),
                TaskSpec("root_fail", "T", dag_depth=0, max_attempts=1),
                TaskSpec("child_strict", "T", dag_depth=1),
                TaskSpec("child_partial", "T", dag_depth=1),
            ],
            [
                EdgeSpec("root_ok", "child_strict", allow_partial=False),
                EdgeSpec("root_fail", "child_partial", allow_partial=True),
            ],
        )

        # Claim both roots.
        t1 = await claim_next_task(pool, tid, "w1")
        t2 = await claim_next_task(pool, tid, "w1")
        assert t1 is not None and t2 is not None
        by_key = {t1.task_key: t1, t2.task_key: t2}

        ok_task = by_key["root_ok"]
        fail_task = by_key["root_fail"]
        assert await commit_task_success(
            pool, tid, ok_task.id, ok_task.fencing_token, "OUT", {"ok": True}
        )
        assert await release_task_retry(
            pool, tid, fail_task.id, fail_task.fencing_token, "boom"
        ) == "DEAD_LETTER"

        promoted = await promote_ready_tasks(pool, tid)
        assert promoted == 2

        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute(
                "SELECT task_key, status, gap_metadata FROM dag_tasks WHERE id = %s",
                (keys["child_partial"],),
            )
            row = await cur.fetchone()
            assert row[1] == "PENDING"
            assert "partial_parents" in (row[2] or {})
    finally:
        await _drop_tenant(tid, pool)


async def test_waiting_quota_does_not_burn_attempts() -> None:
    tid, pool = await _make_tenant()
    await pool.open()
    try:
        run_id = await create_run(pool, tid, "TEST", "quota-wait")
        await enqueue_dag(pool, tid, run_id, [TaskSpec("q1", "T", dag_depth=0)], [])

        first = await claim_next_task(pool, tid, "w1")
        assert first is not None and first.attempt_count == 1

        assert await defer_task_quota(pool, tid, first.id, first.fencing_token, 0.05, "RPM")
        async with tenant_transaction(pool, tid) as conn:
            await conn.execute(
                "UPDATE dag_tasks SET not_before = "
                "clock_timestamp() - interval '1 second' WHERE id = %s",
                (first.id,),
            )

        second = await claim_next_task(pool, tid, "w1")
        assert second is not None
        assert second.previous_status == "WAITING_QUOTA"
        assert second.attempt_count == 1
        assert second.fencing_token == first.fencing_token + 1
    finally:
        await _drop_tenant(tid, pool)


async def test_cooperative_cancellation() -> None:
    tid, pool = await _make_tenant()
    await pool.open()
    try:
        run_id = await create_run(pool, tid, "TEST", "cancel")
        await enqueue_dag(
            pool,
            tid,
            run_id,
            [TaskSpec("running", "T", dag_depth=0), TaskSpec("pending", "T", dag_depth=0)],
            [],
        )
        claimed = await claim_next_task(pool, tid, "w1")
        assert claimed is not None

        cancelled = await cancel_run(pool, tid, run_id)
        assert cancelled == 1

        still_owner, cancel_req = await heartbeat_task(pool, tid, claimed.id, claimed.fencing_token)
        assert still_owner is True
        assert cancel_req is True

        assert await commit_task_success(
            pool, tid, claimed.id, claimed.fencing_token, "OUT", {"done": True}
        )
        status = await reconcile_run_status(pool, tid, run_id)
        assert status in ("PARTIAL", "CANCELLED")
    finally:
        await _drop_tenant(tid, pool)


async def test_zombie_worker_fencing_prevents_artifact_corruption() -> None:
    tid, pool = await _make_tenant()
    await pool.open()
    try:
        run_id = await create_run(pool, tid, "TEST", "zombie")
        await enqueue_dag(pool, tid, run_id, [TaskSpec("z1", "T", dag_depth=0)], [])

        # Worker A claims task (fencing_token=1), then stalls past lease expiry.
        worker_a = await claim_next_task(pool, tid, "worker-A", lease_sec=1)
        assert worker_a is not None and worker_a.fencing_token == 1

        async with tenant_transaction(pool, tid) as conn:
            await conn.execute(
                "UPDATE dag_tasks SET lease_expires_at = "
                "clock_timestamp() - interval '5 seconds' WHERE id = %s",
                (worker_a.id,),
            )

        reaped = await reap_expired_leases(pool, tid)
        assert reaped == 1

        async with tenant_transaction(pool, tid) as conn:
            await conn.execute(
                "UPDATE dag_tasks SET not_before = "
                "clock_timestamp() - interval '1 second' WHERE id = %s",
                (worker_a.id,),
            )

        # Worker B claims task (fencing_token=2) and commits first.
        worker_b = await claim_next_task(pool, tid, "worker-B", lease_sec=60)
        assert worker_b is not None and worker_b.fencing_token == 2
        assert await commit_task_success(
            pool, tid, worker_b.id, worker_b.fencing_token, "RESULT", {"owner": "B"}
        )

        # Zombie Worker A attempts stale commit -> rejected with False.
        stale_ok = await commit_task_success(
            pool, tid, worker_a.id, worker_a.fencing_token, "RESULT", {"owner": "A"}
        )
        assert stale_ok is False

        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute(
                "SELECT content_json FROM artifacts WHERE task_id = %s",
                (worker_b.id,),
            )
            rows = await cur.fetchall()
            assert len(rows) == 1
            assert rows[0][0]["owner"] == "B"
    finally:
        await _drop_tenant(tid, pool)
