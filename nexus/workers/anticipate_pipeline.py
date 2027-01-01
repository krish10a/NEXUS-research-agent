"""W5 Anticipate pipeline: deterministic trends/gaps + optional forecast drafting."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.gateway.errors import GatewayError
from nexus.gateway.service import InferenceGateway
from nexus.intelligence.forecasting import create_forecast
from nexus.intelligence.trends import compute_weekly_trends, detect_research_gaps
from nexus.schemas.core import ForecastProposal, GatewayRequest

Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def run_anticipate_pipeline(
    pool: Pool,
    tenant_id: UUID | str,
    gateway: InferenceGateway | None = None,
) -> dict[str, Any]:
    """Run 0-token trend/gap computation, optionally drafting ForecastProposals."""
    tid = UUID(str(tenant_id))
    signals_written = await compute_weekly_trends(pool, tid)
    gaps = await detect_research_gaps(pool, tid)
    forecast_ids: list[str] = []

    if gateway is not None and gaps:
        top_gap = gaps[0]
        prompt = (
            f"Draft ONE falsifiable ForecastProposal JSON for entity "
            f"'{top_gap['entity_name']}' (disputed={top_gap['disputed_claims']}). "
            "Use p_forecast strictly in {0.10, 0.25, 0.50, 0.75, 0.90} "
            "and a future resolution_date."
        )
        req = GatewayRequest(
            tenant_id=tid,
            task_class="synthesize",
            priority_lane="P3_ANTICIPATE_BG",
            prompt=prompt,
            est_tokens=256,
        )
        try:
            resp = await gateway.invoke(req, response_model=ForecastProposal)
            proposal = ForecastProposal.model_validate(resp.parsed_json)
            fid = await create_forecast(pool, tid, proposal)
            forecast_ids.append(str(fid))
        except GatewayError:
            pass

    return {
        "signals_written": signals_written,
        "research_gaps": gaps,
        "forecasts_created": forecast_ids,
    }
