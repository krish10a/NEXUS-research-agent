"""Discrete Brier-scored forecast ledger and calibration summary."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.db.session import tenant_transaction
from nexus.schemas.core import ForecastProposal

Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def create_forecast(
    pool: Pool,
    tenant_id: UUID | str,
    proposal: ForecastProposal,
) -> UUID:
    """Persist a calibrated discrete-band forecast."""
    tid = UUID(str(tenant_id))
    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            INSERT INTO forecasts (tenant_id, question_text, p_forecast, resolution_date)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (tid, proposal.question_text, proposal.p_forecast, proposal.resolution_date),
        )
        row = await cur.fetchone()
        assert row is not None
        return UUID(str(row[0]))


async def resolve_forecast(
    pool: Pool,
    tenant_id: UUID | str,
    forecast_id: UUID | str,
    outcome: int,
) -> dict[str, Any]:
    """Resolve a forecast with outcome in {0, 1} and return Postgres-generated brier_score."""
    if outcome not in (0, 1):
        raise ValueError(f"outcome must be 0 or 1, got {outcome}.")
    tid = UUID(str(tenant_id))
    fid = UUID(str(forecast_id))

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            UPDATE forecasts
            SET outcome = %s,
                resolved_at = clock_timestamp()
            WHERE id = %s
            RETURNING id, p_forecast, outcome, brier_score, resolved_at
            """,
            (outcome, fid),
        )
        row = await cur.fetchone()
        if row is None:
            raise ValueError(f"Forecast '{fid}' not found.")
        return {
            "id": str(row[0]),
            "p_forecast": float(row[1]),
            "outcome": int(row[2]),
            "brier_score": float(row[3]),
            "resolved_at": row[4].isoformat() if row[4] else None,
        }


async def get_calibration_summary(
    pool: Pool,
    tenant_id: UUID | str,
) -> dict[str, Any]:
    """Compute Brier calibration summary and per-band accuracy bins."""
    tid = UUID(str(tenant_id))
    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                COUNT(*) FILTER (WHERE outcome IS NOT NULL) AS resolved,
                AVG(brier_score) FILTER (WHERE outcome IS NOT NULL) AS avg_brier
            FROM forecasts
            """
        )
        total, resolved, avg_brier = await cur.fetchone()
        total_i = int(total or 0)
        resolved_i = int(resolved or 0)
        agg_brier = round(float(avg_brier), 4) if avg_brier is not None else None
        baseline = 0.25

        bcur = await conn.execute(
            """
            SELECT
                p_forecast,
                COUNT(*) AS n,
                AVG(outcome::numeric) AS freq
            FROM forecasts
            WHERE outcome IS NOT NULL
            GROUP BY p_forecast
            ORDER BY p_forecast ASC
            """
        )
        bins = [
            {
                "band": float(r[0]),
                "count": int(r[1]),
                "empirical_freq": round(float(r[2]), 4),
            }
            for r in await bcur.fetchall()
        ]

    return {
        "total_forecasts": total_i,
        "resolved_count": resolved_i,
        "aggregate_brier": agg_brier,
        "baseline_brier": baseline,
        "beats_baseline": (agg_brier < baseline) if agg_brier is not None else False,
        "calibration_ready": resolved_i >= 25,
        "bins": bins,
    }
