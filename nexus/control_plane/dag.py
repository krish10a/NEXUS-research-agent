"""Deterministic DAG control plane (zero LLM calls).

All database access runs inside tenant_transaction() with prepare_threshold=None.
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.db.session import tenant_transaction

Pool = AsyncConnectionPool[AsyncConnection[Any]]

_PRIORITY_LANE_TO_INT: dict[str, int] = {
    "P0_INTERACTIVE": 10,
    "P1_SCHEDULED_BRIEF": 30,
    "P2_OBSERVE_ENRICH": 50,
    "P3_ANTICIPATE_BG": 80,
}

_INT_TO_PRIORITY_LANE: tuple[tuple[int, str], ...] = (
    (20, "P0_INTERACTIVE"),
    (40, "P1_SCHEDULED_BRIEF"),
    (70, "P2_OBSERVE_ENRICH"),
)


class DAGValidationError(ValueError):
    """Raised when a DAG violates depth, task budget, acyclicity, or allow-list rules."""


@dataclass(frozen=True)
class TaskSpec:
    """Task node specification passed to enqueue_dag or admit_proposed_subtasks."""

    task_key: str
    task_class: str
    dag_depth: int = 0
    priority_lane: str = "P0_INTERACTIVE"
    priority: int | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    max_attempts: int = 3
    idempotency_key: str | None = None


@dataclass(frozen=True)
class EdgeSpec:
    """Directed dependency edge: parent_key must finish before child_key starts."""

    parent_key: str
    child_key: str
    edge_kind: str = "DEPENDS_ON"
    allow_partial: bool = False


def _priority_int(lane: str, explicit: int | None) -> int:
    if explicit is not None:
        return explicit
    return _PRIORITY_LANE_TO_INT.get(lane, 50)


def _priority_lane_from_int(priority: int) -> str:
    for threshold, lane in _INT_TO_PRIORITY_LANE:
        if priority <= threshold:
            return lane
    return "P3_ANTICIPATE_BG"


async def create_run(
    pool: Pool,
    tenant_id: UUID | str,
    mode: str,
    query_text: str,
    *,
    priority: int = 50,
    max_tasks: int = 25,
    max_depth: int = 3,
    max_replan: int = 2,
    token_budget: int = 75000,
    idempotency_key: str | None = None,
) -> UUID:
    """Create a research_run idempotently for the given tenant."""
    if max_depth < 0 or max_depth > 3:
        raise DAGValidationError(f"max_depth must be between 0 and 3, got {max_depth}.")
    if max_tasks < 1:
        raise DAGValidationError(f"max_tasks must be >= 1, got {max_tasks}.")
    lane = _priority_lane_from_int(priority)
    tid = UUID(str(tenant_id))

    async with tenant_transaction(pool, tid) as conn:
        if idempotency_key is not None:
            cur = await conn.execute(
                """
                INSERT INTO research_runs (
                    tenant_id, mode, query_text, priority_lane, priority,
                    max_tasks, max_depth, max_replan, token_budget, budget_tokens,
                    idempotency_key
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL
                DO UPDATE SET updated_at = clock_timestamp()
                RETURNING id
                """,
                (
                    tid,
                    mode,
                    query_text,
                    lane,
                    priority,
                    max_tasks,
                    max_depth,
                    max_replan,
                    token_budget,
                    token_budget,
                    idempotency_key,
                ),
            )
        else:
            cur = await conn.execute(
                """
                INSERT INTO research_runs (
                    tenant_id, mode, query_text, priority_lane, priority,
                    max_tasks, max_depth, max_replan, token_budget, budget_tokens
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    tid,
                    mode,
                    query_text,
                    lane,
                    priority,
                    max_tasks,
                    max_depth,
                    max_replan,
                    token_budget,
                    token_budget,
                ),
            )
        row = await cur.fetchone()
        assert row is not None
        return UUID(str(row[0]))


def _validate_dag_structure(
    tasks: list[TaskSpec],
    edges: list[EdgeSpec],
    *,
    max_depth: int,
    existing_keys: dict[str, int],
) -> None:
    """Validate depth bounds, forward-only edges, and acyclicity via Kahn's algorithm."""
    all_depths: dict[str, int] = dict(existing_keys)
    new_keys: set[str] = set()

    for task in tasks:
        if task.task_key in new_keys:
            raise DAGValidationError(f"Duplicate task_key '{task.task_key}'.")
        if task.dag_depth < 0 or task.dag_depth > max_depth or task.dag_depth > 3:
            raise DAGValidationError(
                f"Task '{task.task_key}' depth {task.dag_depth} exceeds max_depth {max_depth}."
            )
        new_keys.add(task.task_key)
        all_depths[task.task_key] = task.dag_depth

    adj: dict[str, list[str]] = {k: [] for k in all_depths}
    indegree: dict[str, int] = {k: 0 for k in all_depths}

    for edge in edges:
        if edge.parent_key not in all_depths:
            raise DAGValidationError(f"Unknown parent_key '{edge.parent_key}'.")
        if edge.child_key not in all_depths:
            raise DAGValidationError(f"Unknown child_key '{edge.child_key}'.")
        if edge.parent_key == edge.child_key:
            raise DAGValidationError(f"Self-loop detected on task '{edge.parent_key}'.")
        parent_depth = all_depths[edge.parent_key]
        child_depth = all_depths[edge.child_key]
        if parent_depth >= child_depth:
            raise DAGValidationError(
                f"Edge '{edge.parent_key}' (d={parent_depth}) -> '{edge.child_key}' "
                f"(d={child_depth}) violates forward-only depth ordering."
            )
        adj[edge.parent_key].append(edge.child_key)
        indegree[edge.child_key] += 1

    queue: deque[str] = deque(k for k, deg in indegree.items() if deg == 0)
    visited = 0
    while queue:
        node = queue.popleft()
        visited += 1
        for nxt in adj[node]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)

    if visited != len(all_depths):
        raise DAGValidationError("Cycle detected in DAG edges.")


async def enqueue_dag(
    pool: Pool,
    tenant_id: UUID | str,
    run_id: UUID | str,
    tasks: list[TaskSpec],
    edges: list[EdgeSpec],
) -> dict[str, UUID]:
    """Validate and atomically enqueue a DAG of tasks and edges for a run."""
    tid = UUID(str(tenant_id))
    rid = UUID(str(run_id))

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            SELECT max_tasks, max_depth, cancel_requested
            FROM research_runs
            WHERE id = %s
            FOR UPDATE
            """,
            (rid,),
        )
        run_row = await cur.fetchone()
        if run_row is None:
            raise DAGValidationError(f"Research run '{rid}' not found.")
        max_tasks, max_depth, cancel_requested = int(run_row[0]), int(run_row[1]), bool(run_row[2])
        if cancel_requested:
            raise DAGValidationError(f"Research run '{rid}' has cancel_requested=TRUE.")

        cur = await conn.execute(
            "SELECT task_key, id, dag_depth FROM dag_tasks WHERE run_id = %s",
            (rid,),
        )
        existing_rows = await cur.fetchall()
        existing_ids: dict[str, UUID] = {str(r[0]): UUID(str(r[1])) for r in existing_rows}
        existing_depths: dict[str, int] = {str(r[0]): int(r[2]) for r in existing_rows}

        truly_new = [t for t in tasks if t.task_key not in existing_ids]
        if len(existing_ids) + len(truly_new) > max_tasks:
            raise DAGValidationError(
                f"Task budget exceeded: {len(existing_ids)} + {len(truly_new)} > {max_tasks}."
            )

        _validate_dag_structure(tasks, edges, max_depth=max_depth, existing_keys=existing_depths)

        has_parent = {e.child_key for e in edges}
        key_to_id: dict[str, UUID] = dict(existing_ids)

        for task in tasks:
            idem = task.idempotency_key or task.task_key
            initial_status = "BLOCKED" if task.task_key in has_parent else "PENDING"
            prio = _priority_int(task.priority_lane, task.priority)
            cur = await conn.execute(
                """
                INSERT INTO dag_tasks (
                    tenant_id, run_id, task_key, task_class, priority_lane, priority,
                    dag_depth, status, payload, max_attempts, idempotency_key
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
                ON CONFLICT (run_id, idempotency_key) WHERE idempotency_key IS NOT NULL
                DO NOTHING
                RETURNING id
                """,
                (
                    tid,
                    rid,
                    task.task_key,
                    task.task_class,
                    task.priority_lane,
                    prio,
                    task.dag_depth,
                    initial_status,
                    json.dumps(task.payload),
                    task.max_attempts,
                    idem,
                ),
            )
            inserted = await cur.fetchone()
            if inserted is not None:
                key_to_id[task.task_key] = UUID(str(inserted[0]))
            elif task.task_key not in key_to_id:
                cur2 = await conn.execute(
                    "SELECT id FROM dag_tasks WHERE run_id = %s AND task_key = %s",
                    (rid, task.task_key),
                )
                found = await cur2.fetchone()
                if found is not None:
                    key_to_id[task.task_key] = UUID(str(found[0]))

        for edge in edges:
            parent_id = key_to_id[edge.parent_key]
            child_id = key_to_id[edge.child_key]
            await conn.execute(
                """
                INSERT INTO dag_edges (
                    tenant_id, run_id, from_task_id, to_task_id, edge_kind, allow_partial
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (from_task_id, to_task_id) DO NOTHING
                """,
                (tid, rid, parent_id, child_id, edge.edge_kind, edge.allow_partial),
            )

        await conn.execute(
            """
            UPDATE research_runs
            SET status = CASE WHEN status = 'PENDING' THEN 'RUNNING' ELSE status END,
                updated_at = clock_timestamp()
            WHERE id = %s
            """,
            (rid,),
        )
        return key_to_id


async def admit_proposed_subtasks(
    pool: Pool,
    tenant_id: UUID | str,
    run_id: UUID | str,
    parent_task_id: UUID | str,
    proposals: list[TaskSpec],
    allowed_kinds: set[str],
) -> list[UUID]:
    """Admit dynamically proposed child subtasks under strict allow-list & budget caps."""
    if not proposals:
        return []
    tid = UUID(str(tenant_id))
    rid = UUID(str(run_id))
    pid = UUID(str(parent_task_id))

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            SELECT max_tasks, max_depth, max_replan, replan_count,
                   tokens_spent, token_budget, cancel_requested
            FROM research_runs
            WHERE id = %s
            FOR UPDATE
            """,
            (rid,),
        )
        run_row = await cur.fetchone()
        if run_row is None:
            raise DAGValidationError(f"Research run '{rid}' not found.")
        (
            max_tasks,
            max_depth,
            max_replan,
            replan_count,
            tokens_spent,
            token_budget,
            cancel_requested,
        ) = (
            int(run_row[0]),
            int(run_row[1]),
            int(run_row[2]),
            int(run_row[3]),
            int(run_row[4]),
            int(run_row[5]),
            bool(run_row[6]),
        )
        if cancel_requested:
            raise DAGValidationError("Run cancellation requested.")
        if replan_count >= max_replan:
            raise DAGValidationError(f"Replan cap reached ({replan_count}/{max_replan}).")
        if tokens_spent >= token_budget:
            raise DAGValidationError(f"Token budget exhausted ({tokens_spent}/{token_budget}).")

        cur = await conn.execute(
            "SELECT dag_depth, task_key FROM dag_tasks WHERE id = %s AND run_id = %s",
            (pid, rid),
        )
        parent_row = await cur.fetchone()
        if parent_row is None:
            raise DAGValidationError(f"Parent task '{pid}' not found in run '{rid}'.")
        parent_depth = int(parent_row[0])
        child_depth = parent_depth + 1
        if child_depth > max_depth or child_depth > 3:
            raise DAGValidationError(
                f"Child depth {child_depth} exceeds run max_depth {max_depth}."
            )

        for prop in proposals:
            if prop.task_class not in allowed_kinds:
                raise DAGValidationError(
                    f"Task kind '{prop.task_class}' not in allowed_kinds."
                )

        cur = await conn.execute("SELECT COUNT(*) FROM dag_tasks WHERE run_id = %s", (rid,))
        current_count = int((await cur.fetchone())[0])
        if current_count + len(proposals) > max_tasks:
            raise DAGValidationError(
                f"Task budget exceeded: {current_count} + {len(proposals)} > {max_tasks}."
            )

        admitted_ids: list[UUID] = []
        for prop in proposals:
            idem = prop.idempotency_key or prop.task_key
            prio = _priority_int(prop.priority_lane, prop.priority)
            cur = await conn.execute(
                """
                INSERT INTO dag_tasks (
                    tenant_id, run_id, task_key, task_class, priority_lane, priority,
                    dag_depth, status, payload, max_attempts, idempotency_key
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'BLOCKED', %s::jsonb, %s, %s)
                ON CONFLICT (run_id, idempotency_key) WHERE idempotency_key IS NOT NULL
                DO NOTHING
                RETURNING id
                """,
                (
                    tid,
                    rid,
                    prop.task_key,
                    prop.task_class,
                    prop.priority_lane,
                    prio,
                    child_depth,
                    json.dumps(prop.payload),
                    prop.max_attempts,
                    idem,
                ),
            )
            inserted = await cur.fetchone()
            if inserted is None:
                continue
            cid = UUID(str(inserted[0]))
            admitted_ids.append(cid)
            await conn.execute(
                """
                INSERT INTO dag_edges (
                    tenant_id, run_id, from_task_id, to_task_id, edge_kind, allow_partial
                ) VALUES (%s, %s, %s, %s, 'FOLLOW_UP', FALSE)
                ON CONFLICT (from_task_id, to_task_id) DO NOTHING
                """,
                (tid, rid, pid, cid),
            )

        if admitted_ids:
            await conn.execute(
                """
                UPDATE research_runs
                SET replan_count = replan_count + 1, updated_at = clock_timestamp()
                WHERE id = %s
                """,
                (rid,),
            )
            await conn.execute(
                """
                INSERT INTO execution_events (tenant_id, run_id, task_id, event_type, payload)
                VALUES (%s, %s, %s, 'SUBTASKS_ADMITTED', %s::jsonb)
                """,
                (tid, rid, pid, json.dumps({"count": len(admitted_ids)})),
            )
        return admitted_ids


async def promote_ready_tasks(
    pool: Pool,
    tenant_id: UUID | str,
    limit: int = 50,
) -> int:
    """Promote BLOCKED tasks whose parents finished; cascade CANCELLED on required failure."""
    tid = UUID(str(tenant_id))
    promoted = 0

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            SELECT dt.id, dt.run_id
            FROM dag_tasks dt
            WHERE dt.status = 'BLOCKED'
            ORDER BY dt.priority ASC, dt.created_at ASC
            LIMIT %s
            FOR UPDATE SKIP LOCKED
            """,
            (limit,),
        )
        blocked_rows = await cur.fetchall()

        for row in blocked_rows:
            task_id = UUID(str(row[0]))
            ecur = await conn.execute(
                """
                SELECT e.from_task_id, e.allow_partial, p.status
                FROM dag_edges e
                JOIN dag_tasks p ON p.id = e.from_task_id
                WHERE e.to_task_id = %s
                """,
                (task_id,),
            )
            parents = await ecur.fetchall()
            if not parents:
                await conn.execute(
                    """
                    UPDATE dag_tasks
                    SET status = 'PENDING', updated_at = clock_timestamp()
                    WHERE id = %s
                    """,
                    (task_id,),
                )
                promoted += 1
                continue

            hard_failed = [
                str(p[0])
                for p in parents
                if (not bool(p[1])) and str(p[2]) in ("FAILED", "DEAD_LETTER", "CANCELLED")
            ]
            if hard_failed:
                await conn.execute(
                    """
                    UPDATE dag_tasks
                    SET status = 'CANCELLED',
                        wait_reason = 'parent_failed',
                        updated_at = clock_timestamp()
                    WHERE id = %s
                    """,
                    (task_id,),
                )
                continue

            terminal_partial = ("COMPLETED", "PARTIAL", "FAILED", "DEAD_LETTER", "CANCELLED")
            all_ready = True
            gap_parents: list[str] = []
            for p_id, allow_partial, p_status in parents:
                status_str = str(p_status)
                if bool(allow_partial):
                    if status_str not in terminal_partial:
                        all_ready = False
                        break
                    if status_str != "COMPLETED":
                        gap_parents.append(str(p_id))
                elif status_str != "COMPLETED":
                    all_ready = False
                    break

            if all_ready:
                gap_meta = {"partial_parents": gap_parents} if gap_parents else {}
                await conn.execute(
                    """
                    UPDATE dag_tasks
                    SET status = 'PENDING',
                        gap_metadata = %s::jsonb,
                        updated_at = clock_timestamp()
                    WHERE id = %s
                    """,
                    (json.dumps(gap_meta), task_id),
                )
                promoted += 1

    return promoted


async def cancel_run(
    pool: Pool,
    tenant_id: UUID | str,
    run_id: UUID | str,
) -> int:
    """Cooperatively cancel a run and all non-running, non-terminal tasks."""
    tid = UUID(str(tenant_id))
    rid = UUID(str(run_id))

    async with tenant_transaction(pool, tid) as conn:
        await conn.execute(
            """
            UPDATE research_runs
            SET cancel_requested = TRUE, updated_at = clock_timestamp()
            WHERE id = %s
            """,
            (rid,),
        )
        cur = await conn.execute(
            """
            UPDATE dag_tasks
            SET status = 'CANCELLED',
                wait_reason = 'run_cancelled',
                updated_at = clock_timestamp()
            WHERE run_id = %s
              AND status IN (
                  'PENDING', 'READY', 'BLOCKED', 'WAITING', 'WAITING_QUOTA', 'RETRY_SCHEDULED'
              )
            """,
            (rid,),
        )
        cancelled_count = cur.rowcount or 0
        await conn.execute(
            """
            INSERT INTO execution_events (tenant_id, run_id, event_type, payload)
            VALUES (%s, %s, 'RUN_CANCEL_REQUESTED', %s::jsonb)
            """,
            (tid, rid, json.dumps({"cancelled_tasks": cancelled_count})),
        )
        return cancelled_count


async def reconcile_run_status(
    pool: Pool,
    tenant_id: UUID | str,
    run_id: UUID | str,
) -> str:
    """Compute and persist final run status once all tasks reach terminal states."""
    tid = UUID(str(tenant_id))
    rid = UUID(str(run_id))

    async with tenant_transaction(pool, tid) as conn:
        rcur = await conn.execute(
            "SELECT status, cancel_requested FROM research_runs WHERE id = %s FOR UPDATE",
            (rid,),
        )
        rrow = await rcur.fetchone()
        if rrow is None:
            raise DAGValidationError(f"Research run '{rid}' not found.")
        current_status, cancel_requested = str(rrow[0]), bool(rrow[1])

        tcur = await conn.execute(
            "SELECT status, COUNT(*) FROM dag_tasks WHERE run_id = %s GROUP BY status",
            (rid,),
        )
        counts = {str(r[0]): int(r[1]) for r in await tcur.fetchall()}
        if not counts:
            return current_status

        active = (
            "PENDING",
            "READY",
            "BLOCKED",
            "RUNNING",
            "WAITING",
            "WAITING_QUOTA",
            "RETRY_SCHEDULED",
        )
        if any(counts.get(s, 0) > 0 for s in active):
            return current_status

        completed = counts.get("COMPLETED", 0)
        partial = counts.get("PARTIAL", 0)
        failed = counts.get("FAILED", 0) + counts.get("DEAD_LETTER", 0)
        cancelled = counts.get("CANCELLED", 0)

        if cancel_requested and completed == 0 and partial == 0:
            new_status = "CANCELLED"
        elif failed == 0 and partial == 0 and cancelled == 0:
            new_status = "COMPLETED"
        elif completed > 0 or partial > 0:
            new_status = "PARTIAL"
        elif cancelled > 0 and failed == 0:
            new_status = "CANCELLED"
        else:
            new_status = "FAILED"

        await conn.execute(
            """
            UPDATE research_runs
            SET status = %s,
                completed_at = clock_timestamp(),
                updated_at = clock_timestamp()
            WHERE id = %s
            """,
            (new_status, rid),
        )
        return new_status
