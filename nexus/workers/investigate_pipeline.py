"""Bounded Deep Investigate pipeline wiring W1, E1, E2, W2, W3, W4, and W6 inside M1 DAG."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.control_plane.dag import (
    EdgeSpec,
    TaskSpec,
    admit_proposed_subtasks,
    create_run,
    enqueue_dag,
)
from nexus.control_plane.leases import ClaimedTask
from nexus.control_plane.runner import HandlerRegistry, run_worker_slice
from nexus.db.session import tenant_transaction
from nexus.gateway.errors import BudgetExhaustedError
from nexus.gateway.service import InferenceGateway
from nexus.ingest.connectors.base import ConnectorItem
from nexus.retrieval.embedder import Embedder
from nexus.workers.auditor import run_w4_auditor
from nexus.workers.extractor import run_w3_extractor
from nexus.workers.observe_pipeline import ingest_connector_items
from nexus.workers.planner import StoppingState, run_w1_planner, should_stop_replanning
from nexus.workers.synthesizer import run_w6_synthesizer

Pool = AsyncConnectionPool[AsyncConnection[Any]]
ALLOWED_REPLAN_KINDS: set[str] = {"E1_HARVEST", "E2_PROCESS", "W3_EXTRACTOR"}


async def run_investigate_pipeline(
    pool: Pool,
    gateway: InferenceGateway | None,
    tenant_id: UUID | str,
    query_text: str,
    items: list[ConnectorItem],
    *,
    token_budget: int = 75000,
    max_replan: int = 2,
    max_tasks: int = 25,
    embedder: Embedder | None = None,
    worker_id: str = "investigate-worker-1",
) -> tuple[UUID, dict[str, int]]:
    """Run full Deep Investigation DAG with cross-family audit and bounded replanning."""
    tid = UUID(str(tenant_id))
    run_id = await create_run(
        pool,
        tid,
        "INVESTIGATE",
        query_text,
        priority=10,
        max_tasks=max_tasks,
        max_depth=3,
        max_replan=max_replan,
        token_budget=token_budget,
    )

    state: dict[str, Any] = {
        "source_ids": [],
        "claim_ids": [],
        "rejected_quotes": 0,
        "models_used": [],
        "partial_reason": None,
    }

    tasks = [
        TaskSpec("w1_plan", "W1_PLANNER", dag_depth=0, priority_lane="P0_INTERACTIVE"),
        TaskSpec("e1_harvest", "E1_HARVEST", dag_depth=1, priority_lane="P0_INTERACTIVE"),
        TaskSpec("w3_extract", "W3_EXTRACTOR", dag_depth=2, priority_lane="P0_INTERACTIVE"),
        TaskSpec("w4_audit", "W4_AUDITOR", dag_depth=3, priority_lane="P0_INTERACTIVE"),
    ]
    # Note: enforce forward-only depth (0->1->2->3). Synthesize runs post-slice
    # OR directly when DAG finishes so depth stays strictly <= 3.
    edges = [
        EdgeSpec("w1_plan", "e1_harvest", allow_partial=True),
        EdgeSpec("e1_harvest", "w3_extract", allow_partial=True),
        EdgeSpec("w3_extract", "w4_audit", allow_partial=True),
    ]
    await enqueue_dag(pool, tid, run_id, tasks, edges)

    registry = HandlerRegistry()

    async def _handle_plan(task: ClaimedTask) -> tuple[str, dict[str, Any]]:
        spec, meta = await run_w1_planner(gateway, tid, run_id, query_text)
        return "PLAN_SPEC", {"plan": spec.model_dump(mode="json"), "meta": meta}

    async def _handle_harvest(task: ClaimedTask) -> tuple[str, dict[str, Any]]:
        sids = await ingest_connector_items(pool, tid, items, embedder=embedder)
        state["source_ids"] = sids
        return "HARVEST_MANIFEST", {"source_ids": [str(s) for s in sids]}

    async def _handle_extract(task: ClaimedTask) -> tuple[str, dict[str, Any]]:
        if gateway is None:
            state["partial_reason"] = "NO_PROVIDER"
            return "EXTRACTION_SUMMARY", {"admitted": 0, "rejected": 0}
        total_admitted = 0
        total_rejected = 0
        models: set[str] = set()
        for sid in state["source_ids"]:
            try:
                res = await run_w3_extractor(
                    pool, gateway, tid, sid, run_id=run_id, task_id=task.id
                )
            except BudgetExhaustedError:
                state["partial_reason"] = "TOKEN_BUDGET_EXHAUSTED"
                break
            total_admitted += int(res["admitted"])
            total_rejected += int(res["rejected"])
            models.update(res["models_used"])
        state["rejected_quotes"] = total_rejected
        state["models_used"] = sorted(models)
        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute("SELECT id FROM claims ORDER BY recorded_at DESC LIMIT 50")
            state["claim_ids"] = [UUID(str(r[0])) for r in await cur.fetchall()]
        return "EXTRACTION_SUMMARY", {
            "admitted": total_admitted,
            "rejected": total_rejected,
            "models_used": sorted(models),
        }

    async def _handle_audit(task: ClaimedTask) -> tuple[str, dict[str, Any]]:
        if gateway is None or not state["claim_ids"]:
            return "AUDIT_SUMMARY", {"audited": 0}
        try:
            res = await run_w4_auditor(
                pool,
                gateway,
                tid,
                list(state["claim_ids"]),
                run_id=run_id,
                task_id=task.id,
            )
            state["models_used"] = sorted(set(state["models_used"]) | set(res["models_used"]))
        except BudgetExhaustedError:
            state["partial_reason"] = "TOKEN_BUDGET_EXHAUSTED"
            res = {"audited": 0, "partial": True}

        # Evaluate stopping criteria (replan only if allowed and depth allows).
        async with tenant_transaction(pool, tid) as conn:
            rcur = await conn.execute(
                "SELECT tokens_spent, token_budget, replan_count, max_replan "
                "FROM research_runs WHERE id = %s",
                (run_id,),
            )
            rrow = await rcur.fetchone()
        stop, reason = should_stop_replanning(
            StoppingState(
                all_subquestions_supported=bool(state["claim_ids"]) and not state["partial_reason"],
                marginal_new_claims=len(state["claim_ids"]),
                tokens_spent=int(rrow[0]),
                token_budget=int(rrow[1]),
                replan_count=int(rrow[2]),
                max_replan=int(rrow[3]),
            )
        )
        res["stop"] = stop
        res["stop_reason"] = reason
        if (not stop) and task.dag_depth < 3:
            await admit_proposed_subtasks(
                pool,
                tid,
                run_id,
                task.id,
                [TaskSpec(f"replan_{rrow[2]}", "E1_HARVEST", dag_depth=task.dag_depth + 1)],
                ALLOWED_REPLAN_KINDS,
            )
        return "AUDIT_SUMMARY", res

    registry.register("W1_PLANNER", _handle_plan)
    registry.register("E1_HARVEST", _handle_harvest)
    registry.register("W3_EXTRACTOR", _handle_extract)
    registry.register("W4_AUDITOR", _handle_audit)

    stats = await run_worker_slice(pool, tid, registry, worker_id=worker_id, local_concurrency=2)

    # Final synthesis (Layer 7 Citation Compiler) -> marks run PARTIAL if budget/gaps hit.
    deferred_branches = 1 if state["partial_reason"] else 0
    if gateway is not None and state["partial_reason"] != "TOKEN_BUDGET_EXHAUSTED":
        try:
            report = await run_w6_synthesizer(
                pool,
                gateway,
                tid,
                run_id=run_id,
                query_text=query_text,
                sources_scanned=len(state["source_ids"]),
                rejected_quotes=int(state["rejected_quotes"]),
                deferred_branches=deferred_branches,
                prior_models=list(state["models_used"]),
            )
        except BudgetExhaustedError:
            state["partial_reason"] = "TOKEN_BUDGET_EXHAUSTED"
            report = {
                "report_markdown": (
                    f"# {query_text}\n\nPartial report: token budget exhausted.\n\n"
                    "## Coverage, Modality & Gaps\n- Deferred branches: 1\n"
                ),
                "coverage_report": {"partial": True, "reason": "TOKEN_BUDGET_EXHAUSTED"},
            }
    else:
        report = {
            "report_markdown": (
                f"# {query_text}\n\n"
                f"Partial report ({state['partial_reason'] or 'NO_PROVIDER'}).\n\n"
                "## Coverage, Modality & Gaps\n"
                f"- Sources scanned: {len(state['source_ids'])}\n"
                f"- Deferred branches: {deferred_branches}\n"
            ),
            "coverage_report": {
                "partial": True,
                "reason": state["partial_reason"] or "NO_PROVIDER",
            },
        }

    import json

    final_status = "PARTIAL" if state["partial_reason"] else "COMPLETED"
    async with tenant_transaction(pool, tid) as conn:
        await conn.execute(
            """
            INSERT INTO artifacts (
                tenant_id, run_id, artifact_type, content_hash, payload, content_json, byte_size
            ) VALUES (%s, %s, 'INVESTIGATION_REPORT', %s, %s::jsonb, %s::jsonb, %s)
            ON CONFLICT (tenant_id, content_hash) DO UPDATE SET
                payload = EXCLUDED.payload,
                content_json = EXCLUDED.content_json
            """,
            (
                tid,
                run_id,
                f"investigate:{run_id.hex}",
                json.dumps(report),
                json.dumps(report),
                len(json.dumps(report).encode("utf-8")),
            ),
        )
        await conn.execute(
            """
            UPDATE research_runs
            SET status = %s,
                completed_at = clock_timestamp(),
                updated_at = clock_timestamp()
            WHERE id = %s
            """,
            (final_status, run_id),
        )

    return run_id, stats
