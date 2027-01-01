"""Fenced task leasing, heartbeats, atomic commits, quota deferral, and lease reaping."""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.db.session import tenant_transaction

Pool = AsyncConnectionPool[AsyncConnection[Any]]


@dataclass(frozen=True)
class ClaimedTask:
    """Leased DAG task snapshot returned to workers."""

    id: UUID
    run_id: UUID
    task_key: str
    task_class: str
    priority_lane: str
    dag_depth: int
    payload: dict[str, Any]
    gap_metadata: dict[str, Any]
    fencing_token: int
    attempt_count: int
    max_attempts: int
    previous_status: str


async def claim_next_task(
    pool: Pool,
    tenant_id: UUID | str,
    worker_id: str,
    lease_sec: int = 180,
) -> ClaimedTask | None:
    """Atomically claim the highest-priority aged eligible task with a fencing token."""
    tid = UUID(str(tenant_id))

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            WITH candidate AS (
                SELECT id, status AS prev_status
                FROM dag_tasks
                WHERE status IN ('PENDING', 'RETRY_SCHEDULED', 'WAITING_QUOTA')
                  AND not_before <= clock_timestamp()
                ORDER BY priority ASC,
                         (EXTRACT(EPOCH FROM (clock_timestamp() - created_at)) / 3600.0) DESC,
                         created_at ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE dag_tasks dt
            SET status = 'RUNNING',
                worker_id = %s,
                fencing_token = dt.fencing_token + 1,
                attempt_count = dt.attempt_count
                    + CASE WHEN c.prev_status <> 'WAITING_QUOTA' THEN 1 ELSE 0 END,
                lease_expires_at = clock_timestamp() + make_interval(secs => %s),
                wait_reason = NULL,
                updated_at = clock_timestamp()
            FROM candidate c
            WHERE dt.id = c.id
            RETURNING
                dt.id, dt.run_id, dt.task_key, dt.task_class, dt.priority_lane,
                dt.dag_depth, dt.payload, dt.gap_metadata, dt.fencing_token,
                dt.attempt_count, dt.max_attempts, c.prev_status
            """,
            (worker_id, float(lease_sec)),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        return ClaimedTask(
            id=UUID(str(row[0])),
            run_id=UUID(str(row[1])),
            task_key=str(row[2]),
            task_class=str(row[3]),
            priority_lane=str(row[4]),
            dag_depth=int(row[5]),
            payload=dict(row[6] or {}),
            gap_metadata=dict(row[7] or {}),
            fencing_token=int(row[8]),
            attempt_count=int(row[9]),
            max_attempts=int(row[10]),
            previous_status=str(row[11]),
        )


async def heartbeat_task(
    pool: Pool,
    tenant_id: UUID | str,
    task_id: UUID | str,
    fencing_token: int,
    extend_sec: int = 180,
) -> tuple[bool, bool]:
    """Extend a running task lease and return (still_owner, cancel_requested)."""
    tid = UUID(str(tenant_id))
    task_uuid = UUID(str(task_id))

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            UPDATE dag_tasks dt
            SET lease_expires_at = clock_timestamp() + make_interval(secs => %s),
                updated_at = clock_timestamp()
            FROM research_runs rr
            WHERE dt.id = %s
              AND dt.run_id = rr.id
              AND dt.fencing_token = %s
              AND dt.status = 'RUNNING'
            RETURNING rr.cancel_requested
            """,
            (float(extend_sec), task_uuid, fencing_token),
        )
        row = await cur.fetchone()
        if row is None:
            return False, False
        return True, bool(row[0])


async def commit_task_success(
    pool: Pool,
    tenant_id: UUID | str,
    task_id: UUID | str,
    fencing_token: int,
    artifact_type: str,
    content_json: dict[str, Any],
    status: str = "COMPLETED",
) -> bool:
    """Atomically fence-check ownership, write artifact, and mark task terminal."""
    if status not in ("COMPLETED", "PARTIAL"):
        raise ValueError(f"Invalid commit status '{status}'.")
    tid = UUID(str(tenant_id))
    task_uuid = UUID(str(task_id))

    async with tenant_transaction(pool, tid) as conn:
        # Fencing check FIRST: zombie workers cannot write artifacts.
        cur = await conn.execute(
            """
            UPDATE dag_tasks
            SET status = %s,
                lease_expires_at = NULL,
                worker_id = NULL,
                updated_at = clock_timestamp()
            WHERE id = %s
              AND fencing_token = %s
              AND status = 'RUNNING'
            RETURNING run_id
            """,
            (status, task_uuid, fencing_token),
        )
        row = await cur.fetchone()
        if row is None:
            return False
        run_id = UUID(str(row[0]))

        serialized = json.dumps(content_json, sort_keys=True)
        content_hash = f"{task_uuid.hex}:{artifact_type}"
        acur = await conn.execute(
            """
            INSERT INTO artifacts (
                tenant_id, run_id, task_id, artifact_type,
                content_hash, payload, content_json, byte_size
            ) VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
            ON CONFLICT (task_id, artifact_type) WHERE task_id IS NOT NULL
            DO NOTHING
            RETURNING id
            """,
            (
                tid,
                run_id,
                task_uuid,
                artifact_type,
                content_hash,
                serialized,
                serialized,
                len(serialized.encode("utf-8")),
            ),
        )
        arow = await acur.fetchone()
        artifact_id: UUID | None = UUID(str(arow[0])) if arow is not None else None
        if artifact_id is None:
            ecur = await conn.execute(
                "SELECT id FROM artifacts WHERE task_id = %s AND artifact_type = %s",
                (task_uuid, artifact_type),
            )
            erow = await ecur.fetchone()
            if erow is not None:
                artifact_id = UUID(str(erow[0]))

        await conn.execute(
            """
            UPDATE dag_tasks
            SET output_artifact_id = %s,
                result_artifact_id = %s
            WHERE id = %s
            """,
            (artifact_id, artifact_id, task_uuid),
        )
        await conn.execute(
            """
            INSERT INTO execution_events (tenant_id, run_id, task_id, event_type, payload)
            VALUES (%s, %s, %s, 'TASK_COMPLETED', %s::jsonb)
            """,
            (
                tid,
                run_id,
                task_uuid,
                json.dumps({"artifact_type": artifact_type, "status": status}),
            ),
        )
        return True


async def defer_task_quota(
    pool: Pool,
    tenant_id: UUID | str,
    task_id: UUID | str,
    fencing_token: int,
    retry_after_sec: float,
    wait_reason: str,
) -> bool:
    """Release a leased task back to WAITING_QUOTA without burning attempt_count."""
    tid = UUID(str(tenant_id))
    task_uuid = UUID(str(task_id))
    delay = max(0.05, float(retry_after_sec))

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            UPDATE dag_tasks
            SET status = 'WAITING_QUOTA',
                not_before = clock_timestamp() + make_interval(secs => %s),
                wait_reason = %s,
                lease_expires_at = NULL,
                worker_id = NULL,
                updated_at = clock_timestamp()
            WHERE id = %s
              AND fencing_token = %s
              AND status = 'RUNNING'
            """,
            (delay, wait_reason, task_uuid, fencing_token),
        )
        return (cur.rowcount or 0) > 0


async def release_task_retry(
    pool: Pool,
    tenant_id: UUID | str,
    task_id: UUID | str,
    fencing_token: int,
    error_detail: str,
    base_backoff_sec: float = 5.0,
) -> str | None:
    """Reschedule task with full-jitter exponential backoff, or move to DEAD_LETTER."""
    tid = UUID(str(tenant_id))
    task_uuid = UUID(str(task_id))

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            SELECT attempt_count, max_attempts, run_id
            FROM dag_tasks
            WHERE id = %s
              AND fencing_token = %s
              AND status = 'RUNNING'
            FOR UPDATE
            """,
            (task_uuid, fencing_token),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        attempt_count, max_attempts, run_id = int(row[0]), int(row[1]), UUID(str(row[2]))

        if attempt_count >= max_attempts:
            new_status = "DEAD_LETTER"
            delay = 0.0
        else:
            new_status = "RETRY_SCHEDULED"
            cap = min(60.0, base_backoff_sec * (2 ** max(0, attempt_count - 1)))
            delay = random.uniform(0.0, cap)

        await conn.execute(
            """
            UPDATE dag_tasks
            SET status = %s,
                not_before = clock_timestamp() + make_interval(secs => %s),
                error_detail = %s,
                lease_expires_at = NULL,
                worker_id = NULL,
                updated_at = clock_timestamp()
            WHERE id = %s
            """,
            (new_status, delay, error_detail[:2000], task_uuid),
        )
        await conn.execute(
            """
            INSERT INTO execution_events (tenant_id, run_id, task_id, event_type, payload)
            VALUES (%s, %s, %s, %s, %s::jsonb)
            """,
            (
                tid,
                run_id,
                task_uuid,
                "TASK_DEAD_LETTER" if new_status == "DEAD_LETTER" else "TASK_RETRY_SCHEDULED",
                json.dumps({"attempt": attempt_count, "error": error_detail[:300]}),
            ),
        )
        return new_status


async def reap_expired_leases(
    pool: Pool,
    tenant_id: UUID | str,
    limit: int = 50,
) -> int:
    """Reclaim RUNNING tasks with expired leases to RETRY_SCHEDULED or DEAD_LETTER."""
    tid = UUID(str(tenant_id))

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            WITH expired AS (
                SELECT id, attempt_count, max_attempts
                FROM dag_tasks
                WHERE status = 'RUNNING'
                  AND lease_expires_at < clock_timestamp()
                ORDER BY lease_expires_at ASC
                LIMIT %s
                FOR UPDATE SKIP LOCKED
            )
            UPDATE dag_tasks dt
            SET status = CASE
                    WHEN e.attempt_count >= e.max_attempts THEN 'DEAD_LETTER'
                    ELSE 'RETRY_SCHEDULED'
                END,
                not_before = clock_timestamp(),
                error_detail = COALESCE(dt.error_detail, 'lease_expired'),
                lease_expires_at = NULL,
                worker_id = NULL,
                updated_at = clock_timestamp()
            FROM expired e
            WHERE dt.id = e.id
            """,
            (limit,),
        )
        return cur.rowcount or 0
