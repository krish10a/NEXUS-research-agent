"""Pure event-driven sub-agent execution monitor (zero polling timers).

Uses asyncio.Queue fan-out + asyncio.Task.add_done_callback + asyncio.Event countdown.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class MonitorEvent:
    """Single real-time event emitted by ExecutionMonitor."""

    event_type: str  # "stage" | "subagent" | "answer" | "done" | "error"
    stage: str
    agent: str
    status: str  # "started" | "done" | "failed" | "skipped" | "info"
    label: str
    detail: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    elapsed_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ExecutionMonitor:
    """Reactive event bus and DAG coordinator for concurrent sub-agents."""

    def __init__(self) -> None:
        self._start_ts = time.monotonic()
        self._subscribers: list[asyncio.Queue[MonitorEvent | None]] = []
        self.history: list[MonitorEvent] = []
        self._closed = False

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self._start_ts) * 1000)

    def subscribe(self) -> asyncio.Queue[MonitorEvent | None]:
        """Attach a new non-blocking subscriber queue (e.g., SSE or Telegram updater)."""
        q: asyncio.Queue[MonitorEvent | None] = asyncio.Queue()
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[MonitorEvent | None]) -> None:
        if q in self._subscribers:
            self._subscribers.remove(q)

    def emit(
        self,
        *,
        event_type: str,
        stage: str,
        agent: str,
        status: str,
        label: str,
        detail: str = "",
        meta: dict[str, Any] | None = None,
    ) -> MonitorEvent:
        """Emit an event immediately to all subscribers without sleeping or polling."""
        evt = MonitorEvent(
            event_type=event_type,
            stage=stage,
            agent=agent,
            status=status,
            label=label,
            detail=detail,
            meta=dict(meta or {}),
            elapsed_ms=self.elapsed_ms(),
        )
        self.history.append(evt)
        for q in list(self._subscribers):
            q.put_nowait(evt)
        return evt

    def close(self) -> None:
        """Signal end-of-stream (None sentinel) to all subscribers immediately."""
        if self._closed:
            return
        self._closed = True
        for q in list(self._subscribers):
            q.put_nowait(None)

    def spawn_subagent(
        self,
        *,
        stage: str,
        name: str,
        label: str,
        coro: Awaitable[Any],
        summarize: Callable[[Any], str] | None = None,
        on_complete: Callable[[asyncio.Task[Any]], None] | None = None,
    ) -> asyncio.Task[Any]:
        """Launch a sub-agent task with an instant done-callback event emitter."""
        t0 = time.monotonic()
        self.emit(
            event_type="subagent",
            stage=stage,
            agent=name,
            status="started",
            label=label,
        )
        task: asyncio.Task[Any] = asyncio.create_task(coro, name=name)  # type: ignore[arg-type]

        def _done(finished: asyncio.Task[Any]) -> None:
            dt_ms = int((time.monotonic() - t0) * 1000)
            if finished.cancelled():
                self.emit(
                    event_type="subagent",
                    stage=stage,
                    agent=name,
                    status="failed",
                    label=f"{label} cancelled",
                    meta={"task_ms": dt_ms},
                )
            elif finished.exception() is not None:
                exc = finished.exception()
                self.emit(
                    event_type="subagent",
                    stage=stage,
                    agent=name,
                    status="failed",
                    label=f"{label} failed",
                    detail=f"{type(exc).__name__}",
                    meta={"task_ms": dt_ms},
                )
            else:
                result = finished.result()
                detail = summarize(result) if summarize is not None else "done"
                self.emit(
                    event_type="subagent",
                    stage=stage,
                    agent=name,
                    status="done",
                    label=label,
                    detail=detail,
                    meta={"task_ms": dt_ms},
                )
            if on_complete is not None:
                on_complete(finished)

        task.add_done_callback(_done)
        return task

    async def wait_for_group(self, tasks: list[asyncio.Task[Any]]) -> list[Any]:
        """Reactively wake the instant remaining task count hits 0 (zero sleep/polling)."""
        if not tasks:
            return []
        remaining = len(tasks)
        done_event = asyncio.Event()

        def _tick(_t: asyncio.Task[Any]) -> None:
            nonlocal remaining
            remaining -= 1
            if remaining <= 0:
                done_event.set()

        for t in tasks:
            if t.done():
                _tick(t)
            else:
                t.add_done_callback(_tick)

        if not done_event.is_set():
            await done_event.wait()

        results: list[Any] = []
        for t in tasks:
            if t.cancelled() or t.exception() is not None:
                results.append(None)
            else:
                results.append(t.result())
        return results
