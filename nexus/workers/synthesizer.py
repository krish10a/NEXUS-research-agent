"""W6_SYNTHESIZER worker: synthesizes verified claims through Layer 7 Citation Compiler."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.db.session import tenant_transaction
from nexus.evidence.firewall import compile_and_audit_citations
from nexus.gateway.service import InferenceGateway
from nexus.schemas.core import GatewayRequest

Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def run_w6_synthesizer(
    pool: Pool,
    gateway: InferenceGateway,
    tenant_id: UUID | str,
    *,
    run_id: UUID | None = None,
    task_id: UUID | None = None,
    query_text: str = "Daily research briefing",
    sources_scanned: int = 0,
    rejected_quotes: int = 0,
    deferred_branches: int = 0,
    prior_models: list[str] | None = None,
    max_claims: int = 20,
) -> dict[str, Any]:
    """Synthesize a grounded Markdown briefing and audit all [claim:<uuid>] citations."""
    tid = UUID(str(tenant_id))

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            SELECT id, statement, epistemic_status, indep_cluster_count
            FROM claims
            ORDER BY indep_cluster_count DESC, recorded_at DESC
            LIMIT %s
            """,
            (max_claims,),
        )
        claims = [
            {
                "id": str(r[0]),
                "statement": str(r[1]),
                "epistemic_status": str(r[2]),
                "indep_cluster_count": int(r[3]),
            }
            for r in await cur.fetchall()
        ]

    models_used = list(prior_models or [])
    if not claims:
        raw_md = f"# {query_text}\n\nNo verified claims were admitted in this cycle."
    else:
        bullet_list = "\n".join(
            f"- [{c['epistemic_status']}] {c['statement']} [claim:{c['id']}]" for c in claims
        )
        prompt = (
            f"Write a concise Daily Briefing answering: {query_text}\n"
            "Cite ONLY claims from the list below using their exact [claim:<uuid>] tags.\n\n"
            f"{bullet_list}"
        )
        req = GatewayRequest(
            tenant_id=tid,
            run_id=run_id,
            task_id=task_id,
            task_class="synthesize",
            priority_lane="P1_SCHEDULED_BRIEF",
            prompt=prompt,
            system_prompt="You are a grounded research synthesizer. Cite claims verbatim.",
            est_tokens=max(256, len(prompt) // 4),
        )
        resp = await gateway.invoke(req)
        models_used.append(resp.provider_key)
        raw_md = resp.content

    audited_md = await compile_and_audit_citations(
        pool,
        tid,
        raw_md,
        sources_scanned=sources_scanned,
        rejected_quotes=rejected_quotes,
        deferred_branches=deferred_branches,
        models_used=models_used,
    )
    return {
        "report_markdown": audited_md,
        "coverage_report": {
            "sources_scanned": sources_scanned,
            "claims_available": len(claims),
            "rejected_quotes": rejected_quotes,
            "deferred_branches": deferred_branches,
            "models_used": sorted(set(models_used)),
        },
    }
