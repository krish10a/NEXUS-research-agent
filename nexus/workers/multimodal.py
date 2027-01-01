"""W2 Multimodal Analyst worker (YouTube, PDF figures, and 5-video comparison DAG)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.control_plane.dag import EdgeSpec, TaskSpec, create_run, enqueue_dag
from nexus.control_plane.leases import ClaimedTask
from nexus.control_plane.runner import HandlerRegistry, run_worker_slice
from nexus.gateway.service import InferenceGateway
from nexus.ingest.connectors.base import ConnectorItem
from nexus.multimodal.pdf_parser import parse_pdf_with_selective_vision
from nexus.multimodal.youtube import VideoMetadata, process_youtube_video
from nexus.retrieval.embedder import Embedder
from nexus.workers.observe_pipeline import ingest_connector_items
from nexus.workers.synthesizer import run_w6_synthesizer

Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def run_video_comparison_dag(
    pool: Pool,
    gateway: InferenceGateway | None,
    tenant_id: UUID | str,
    videos: list[tuple[VideoMetadata, str | None, bool]],
    *,
    query_text: str = "Multi-video comparison",
    embedder: Embedder | None = None,
    worker_id: str = "multimodal-worker-1",
) -> tuple[UUID, dict[str, int], list[dict[str, Any]]]:
    """Run an independent-per-video multimodal DAG -> cross-video synthesis."""
    tid = UUID(str(tenant_id))
    run_id = await create_run(
        pool,
        tid,
        "VIDEO_COMPARE",
        query_text,
        priority=20,
        max_tasks=max(10, len(videos) + 4),
        max_depth=3,
    )

    items = [
        ConnectorItem(
            source_kind="YOUTUBE",
            external_id=meta.video_id,
            url=meta.url,
            title=meta.title,
            text=meta.description or meta.title,
            origin_org=meta.channel_title or "YouTube",
            authority_tier=2,
        )
        for meta, _, _ in videos
    ]
    source_ids = await ingest_connector_items(pool, tid, items, embedder=embedder)

    results: list[dict[str, Any]] = []
    tasks: list[TaskSpec] = []
    edges: list[EdgeSpec] = []

    for i in range(len(videos)):
        tk = f"video_{i}"
        tasks.append(
            TaskSpec(
                task_key=tk,
                task_class="ANALYZE_VIDEO_MULTIMODAL",
                dag_depth=0,
                priority_lane="P0_INTERACTIVE",
                payload={"index": i},
            )
        )
        edges.append(EdgeSpec(parent_key=tk, child_key="compare_synth", allow_partial=True))

    tasks.append(
        TaskSpec(
            task_key="compare_synth",
            task_class="COMPARE_VIDEOS",
            dag_depth=1,
            priority_lane="P0_INTERACTIVE",
        )
    )
    await enqueue_dag(pool, tid, run_id, tasks, edges)

    registry = HandlerRegistry()

    async def _handle_video(task: ClaimedTask) -> tuple[str, dict[str, Any]]:
        idx = int(task.payload["index"])
        meta, transcript, req_visual = videos[idx]
        sid = source_ids[idx]
        res = await process_youtube_video(
            pool,
            tid,
            gateway,
            sid,
            meta,
            transcript_text=transcript,
            require_visual=req_visual,
            lane="P0_INTERACTIVE",
        )
        res["video_id"] = meta.video_id
        res["source_id"] = str(sid)
        results.append(res)
        return "VIDEO_ANALYSIS", res

    async def _handle_compare(task: ClaimedTask) -> tuple[str, dict[str, Any]]:
        if gateway is None:
            return "VIDEO_COMPARISON_REPORT", {"videos": results, "report_markdown": ""}
        synth = await run_w6_synthesizer(
            pool,
            gateway,
            tid,
            run_id=run_id,
            task_id=task.id,
            query_text=query_text,
            sources_scanned=len(videos),
        )
        synth["videos"] = results
        return "VIDEO_COMPARISON_REPORT", synth

    registry.register("ANALYZE_VIDEO_MULTIMODAL", _handle_video)
    registry.register("COMPARE_VIDEOS", _handle_compare)

    stats = await run_worker_slice(pool, tid, registry, worker_id=worker_id, local_concurrency=3)
    return run_id, stats, results


async def handle_analyze_pdf_figures(
    pdf_bytes: bytes,
    *,
    gateway: InferenceGateway | None = None,
    tenant_id: UUID | None = None,
    max_vision_pages: int = 4,
) -> dict[str, Any]:
    """Thin wrapper for the ANALYZE_PDF_FIGURES DAG handler."""
    return await parse_pdf_with_selective_vision(
        pdf_bytes,
        gateway=gateway,
        tenant_id=tenant_id,
        max_vision_pages=max_vision_pages,
    )
