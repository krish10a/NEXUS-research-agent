"""End-to-end M2 Daily Briefing vertical slice wired inside the M1 Control Plane DAG."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.control_plane.dag import EdgeSpec, TaskSpec, create_run, enqueue_dag
from nexus.control_plane.leases import ClaimedTask
from nexus.control_plane.runner import HandlerRegistry, run_worker_slice
from nexus.db.session import tenant_transaction
from nexus.gateway.service import InferenceGateway
from nexus.ingest.chunker import chunk_text
from nexus.ingest.connectors.base import ConnectorItem
from nexus.ingest.dedup import (
    canonicalize_url,
    extract_outbound_primary_ids,
    extract_root_domain,
    resolve_corroboration_cluster,
    sha256_text,
    simhash64,
)
from nexus.retrieval.embedder import Embedder, format_pgvector, get_default_embedder
from nexus.workers.extractor import run_w3_extractor
from nexus.workers.synthesizer import run_w6_synthesizer

Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def ingest_connector_items(
    pool: Pool,
    tenant_id: UUID | str,
    items: list[ConnectorItem],
    *,
    embedder: Embedder | None = None,
) -> list[UUID]:
    """Ingest, deduplicate, cluster, chunk, and embed Tier-0 items into PostgreSQL."""
    tid = UUID(str(tenant_id))
    emb = embedder or get_default_embedder()
    ingested_ids: list[UUID] = []

    for item in items:
        canon_url = canonicalize_url(item.url)
        root_domain = extract_root_domain(canon_url)
        content_hash = sha256_text(f"{canon_url}\n{item.title}\n{item.text}")
        sh = simhash64(f"{item.title} {item.text}")
        outbound_ids = extract_outbound_primary_ids(f"{item.title}\n{item.text}")

        async with tenant_transaction(pool, tid) as conn:
            ecur = await conn.execute(
                "SELECT id FROM sources WHERE tenant_id = %s AND canonical_url = %s",
                (tid, canon_url),
            )
            existing = await ecur.fetchone()
            if existing is not None:
                ingested_ids.append(UUID(str(existing[0])))
                continue

            async with conn.cursor() as cur:
                cluster_id, is_canon = await resolve_corroboration_cluster(
                    cur,
                    tid,
                    canon_url,
                    sh,
                    outbound_ids,
                    authority_tier=item.authority_tier,
                )

            scur = await conn.execute(
                """
                INSERT INTO sources (
                    tenant_id, source_kind, external_id, canonical_url, title,
                    authors, published_at, content_hash, simhash_64,
                    corroboration_cluster_id, is_canonical_rep,
                    root_domain, origin_org, authority_tier,
                    etag, last_modified, outbound_primary_ids, raw_text
                ) VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s
                )
                ON CONFLICT (tenant_id, content_hash) DO NOTHING
                RETURNING id
                """,
                (
                    tid,
                    item.source_kind if item.source_kind in {
                        "ARXIV", "RSS", "GITHUB", "YOUTUBE", "OPENALEX", "PDF", "WEB", "MANUAL"
                    } else "WEB",
                    item.external_id,
                    canon_url,
                    item.title,
                    item.authors,
                    item.published_at,
                    content_hash,
                    sh,
                    cluster_id,
                    is_canon,
                    root_domain,
                    item.origin_org,
                    item.authority_tier,
                    item.etag,
                    item.last_modified,
                    outbound_ids,
                    item.text,
                ),
            )
            srow = await scur.fetchone()
            if srow is None:
                continue
            source_id = UUID(str(srow[0]))
            ingested_ids.append(source_id)

            chunks = chunk_text(item.text)
            if chunks:
                vectors = emb.embed([c.content for c in chunks])
                for span, vec in zip(chunks, vectors, strict=True):
                    await conn.execute(
                        """
                        INSERT INTO source_chunks (
                            tenant_id, source_id, chunk_index, section_path,
                            text_content, char_start, char_end, embedding
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::halfvec(384))
                        ON CONFLICT (source_id, chunk_index) DO NOTHING
                        """,
                        (
                            tid,
                            source_id,
                            span.chunk_index,
                            span.section_path,
                            span.content,
                            span.char_start,
                            span.char_end,
                            format_pgvector(vec),
                        ),
                    )
    return ingested_ids


async def run_daily_briefing_pipeline(
    pool: Pool,
    gateway: InferenceGateway | None,
    tenant_id: UUID | str,
    items: list[ConnectorItem],
    *,
    query_text: str = "Daily AI Research Briefing",
    worker_id: str = "briefing-worker-1",
    embedder: Embedder | None = None,
) -> tuple[UUID, dict[str, int]]:
    """Run Tier-0 ingest -> W3 extract -> W6 synthesize inside the M1 Control Plane DAG."""
    tid = UUID(str(tenant_id))
    run_id = await create_run(
        pool,
        tid,
        "DAILY_BRIEFING",
        query_text,
        priority=30,
        max_tasks=20,
        max_depth=3,
    )

    state: dict[str, Any] = {
        "source_ids": [],
        "rejected_quotes": 0,
        "models_used": [],
    }

    tasks: list[TaskSpec] = [
        TaskSpec(
            task_key="tier0_ingest",
            task_class="TIER0_INGEST",
            dag_depth=0,
            priority_lane="P1_SCHEDULED_BRIEF",
        )
    ]
    edges: list[EdgeSpec] = []

    if gateway is not None:
        tasks.append(
            TaskSpec(
                task_key="w3_extract",
                task_class="W3_EXTRACTOR",
                dag_depth=1,
                priority_lane="P1_SCHEDULED_BRIEF",
            )
        )
        edges.append(EdgeSpec(parent_key="tier0_ingest", child_key="w3_extract"))

        tasks.append(
            TaskSpec(
                task_key="w6_synthesize",
                task_class="W6_SYNTHESIZER",
                dag_depth=2,
                priority_lane="P1_SCHEDULED_BRIEF",
            )
        )
        edges.append(
            EdgeSpec(parent_key="w3_extract", child_key="w6_synthesize", allow_partial=True)
        )

    await enqueue_dag(pool, tid, run_id, tasks, edges)

    registry = HandlerRegistry()

    async def _handle_ingest(task: ClaimedTask) -> tuple[str, dict[str, Any]]:
        sids = await ingest_connector_items(pool, tid, items, embedder=embedder)
        state["source_ids"] = sids
        return "INGEST_MANIFEST", {"source_ids": [str(s) for s in sids], "count": len(sids)}

    registry.register("TIER0_INGEST", _handle_ingest)

    if gateway is not None:

        async def _handle_extract(task: ClaimedTask) -> tuple[str, dict[str, Any]]:
            total_admitted = 0
            total_rejected = 0
            models: set[str] = set()
            for sid in state["source_ids"]:
                res = await run_w3_extractor(
                    pool, gateway, tid, sid, run_id=run_id, task_id=task.id
                )
                total_admitted += int(res["admitted"])
                total_rejected += int(res["rejected"])
                models.update(res["models_used"])
            state["rejected_quotes"] = total_rejected
            state["models_used"] = sorted(models)
            return "EXTRACTION_SUMMARY", {
                "admitted": total_admitted,
                "rejected": total_rejected,
                "models_used": sorted(models),
            }

        async def _handle_synthesize(task: ClaimedTask) -> tuple[str, dict[str, Any]]:
            res = await run_w6_synthesizer(
                pool,
                gateway,
                tid,
                run_id=run_id,
                task_id=task.id,
                query_text=query_text,
                sources_scanned=len(state["source_ids"]),
                rejected_quotes=int(state["rejected_quotes"]),
                prior_models=list(state["models_used"]),
            )
            return "DAILY_BRIEFING_REPORT", res

        registry.register("W3_EXTRACTOR", _handle_extract)
        registry.register("W6_SYNTHESIZER", _handle_synthesize)

    stats = await run_worker_slice(pool, tid, registry, worker_id=worker_id, local_concurrency=2)
    return run_id, stats
