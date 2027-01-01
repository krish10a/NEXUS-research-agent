"""Deterministic worker slice runner orchestrating M1 control plane tasks."""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, Protocol
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.control_plane.dag import promote_ready_tasks, reconcile_run_status
from nexus.control_plane.leases import (
    ClaimedTask,
    claim_next_task,
    commit_task_success,
    defer_task_quota,
    heartbeat_task,
    reap_expired_leases,
    release_task_retry,
)
from nexus.gateway.errors import BudgetExhaustedError, QuotaDeferredError

Pool = AsyncConnectionPool[AsyncConnection[Any]]


class TaskHandler(Protocol):
    """Handler contract returning (artifact_type, content_json) for a claimed task."""

    async def __call__(self, task: ClaimedTask) -> tuple[str, dict[str, Any]]: ...


class HandlerRegistry:
    """Maps task_class names to deterministic or worker callables."""

    def __init__(self) -> None:
        self._handlers: dict[str, TaskHandler] = {}

    def register(self, task_class: str, handler: TaskHandler) -> None:
        self._handlers[task_class] = handler

    def get(self, task_class: str) -> TaskHandler | None:
        return self._handlers.get(task_class)


async def _execute_one(
    pool: Pool,
    tenant_id: UUID | str,
    task: ClaimedTask,
    handler: TaskHandler,
    *,
    heartbeat_sec: float,
    stats: dict[str, int],
    base_backoff_sec: float,
) -> None:
    stop_hb = asyncio.Event()
    lost_or_cancelled = asyncio.Event()

    async def _heartbeat_loop() -> None:
        while not stop_hb.is_set():
            try:
                await asyncio.wait_for(stop_hb.wait(), timeout=heartbeat_sec)
                return
            except TimeoutError:
                pass
            still_owner, cancel_req = await heartbeat_task(
                pool, tenant_id, task.id, task.fencing_token
            )
            if (not still_owner) or cancel_req:
                lost_or_cancelled.set()
                return

    hb_task = asyncio.create_task(_heartbeat_loop())
    exec_task = asyncio.create_task(handler(task))
    cancel_waiter = asyncio.create_task(lost_or_cancelled.wait())

    try:
        done, pending = await asyncio.wait(
            {exec_task, cancel_waiter},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for p in pending:
            p.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await p

        if cancel_waiter in done and lost_or_cancelled.is_set():
            stats["stale_rejected"] += 1
            return

        artifact_type, content_json = exec_task.result()
        committed = await commit_task_success(
            pool,
            tenant_id,
            task.id,
            task.fencing_token,
            artifact_type,
            content_json,
        )
        if committed:
            stats["completed"] += 1
        else:
            stats["stale_rejected"] += 1
    except QuotaDeferredError as exc:
        await defer_task_quota(
            pool,
            tenant_id,
            task.id,
            task.fencing_token,
            exc.retry_after_sec,
            exc.reason,
        )
        stats["deferred"] += 1
    except BudgetExhaustedError as exc:
        new_status = await release_task_retry(
            pool,
            tenant_id,
            task.id,
            task.fencing_token,
            str(exc),
            base_backoff_sec=base_backoff_sec,
        )
        if new_status == "DEAD_LETTER":
            stats["dead_letter"] += 1
        elif new_status == "RETRY_SCHEDULED":
            stats["retried"] += 1
        else:
            stats["stale_rejected"] += 1
    except asyncio.CancelledError:
        stats["stale_rejected"] += 1
    except Exception as exc:
        new_status = await release_task_retry(
            pool,
            tenant_id,
            task.id,
            task.fencing_token,
            f"{type(exc).__name__}: {exc}",
            base_backoff_sec=base_backoff_sec,
        )
        if new_status == "DEAD_LETTER":
            stats["dead_letter"] += 1
        elif new_status == "RETRY_SCHEDULED":
            stats["retried"] += 1
        else:
            stats["stale_rejected"] += 1
    finally:
        stop_hb.set()
        hb_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await hb_task


async def run_worker_slice(
    pool: Pool,
    tenant_id: UUID | str,
    registry: HandlerRegistry,
    *,
    worker_id: str,
    soft_deadline_sec: float = 720.0,
    local_concurrency: int = 3,
    heartbeat_sec: float = 25.0,
    base_backoff_sec: float = 5.0,
) -> dict[str, int]:
    """Drain eligible DAG tasks until queue is empty/deferred or soft deadline expires."""
    deadline = time.monotonic() + soft_deadline_sec
    stats: dict[str, int] = {
        "reaped": 0,
        "promoted": 0,
        "claimed": 0,
        "completed": 0,
        "deferred": 0,
        "retried": 0,
        "dead_letter": 0,
        "stale_rejected": 0,
    }
    touched_runs: set[UUID] = set()

    while time.monotonic() < deadline:
        stats["reaped"] += await reap_expired_leases(pool, tenant_id)
        stats["promoted"] += await promote_ready_tasks(pool, tenant_id)

        batch: list[ClaimedTask] = []
        for _ in range(max(1, local_concurrency)):
            task = await claim_next_task(pool, tenant_id, worker_id)
            if task is None:
                break
            batch.append(task)
            touched_runs.add(task.run_id)
            stats["claimed"] += 1

        if not batch:
            break

        coros = []
        for task in batch:
            handler = registry.get(task.task_class)
            if handler is None:
                new_status = await release_task_retry(
                    pool,
                    tenant_id,
                    task.id,
                    task.fencing_token,
                    f"No handler registered for task_class '{task.task_class}'",
                    base_backoff_sec=base_backoff_sec,
                )
                if new_status == "DEAD_LETTER":
                    stats["dead_letter"] += 1
                elif new_status == "RETRY_SCHEDULED":
                    stats["retried"] += 1
                continue
            coros.append(
                _execute_one(
                    pool,
                    tenant_id,
                    task,
                    handler,
                    heartbeat_sec=heartbeat_sec,
                    stats=stats,
                    base_backoff_sec=base_backoff_sec,
                )
            )
        if coros:
            await asyncio.gather(*coros)

        stats["promoted"] += await promote_ready_tasks(pool, tenant_id)
        for run_id in list(touched_runs):
            await reconcile_run_status(pool, tenant_id, run_id)

    return stats
