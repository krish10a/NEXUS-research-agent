"""4-channel orthogonal trend intelligence, Shannon entropy, and CUSUM changepoints.

100% deterministic SQL + NumPy/SciPy — zero LLM-generated numbers.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID

import numpy as np
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.db.session import tenant_transaction

Pool = AsyncConnectionPool[AsyncConnection[Any]]
FORMULA_VERSION = 1


def compute_shannon_entropy(channel_counts: dict[str, float]) -> float:
    """Compute Shannon entropy H = -sum(p_i * log2(p_i)) over positive channel values."""
    vals = [max(0.0, float(v)) for v in channel_counts.values() if v > 0.0]
    total = sum(vals)
    if total <= 0.0 or len(vals) <= 1:
        return 0.0
    entropy = 0.0
    for v in vals:
        p = v / total
        entropy -= p * math.log2(p)
    return round(float(entropy), 4)


def detect_cusum_changepoint(
    series: list[float],
    *,
    k: float = 0.5,
    h: float = 4.0,
) -> tuple[bool, float]:
    """Two-sided CUSUM over normalized weekly deltas detecting sustained regime shifts."""
    if len(series) < 3:
        return False, 0.0
    arr = np.asarray(series, dtype=float)
    deltas = np.diff(arr)
    std = float(np.std(deltas))
    if std <= 1e-9:
        # Constant ramp or flat series: measure relative to non-zero mean magnitude.
        mean_abs = float(np.mean(np.abs(deltas)))
        if mean_abs <= 1e-9:
            return False, 0.0
        z = deltas / mean_abs
    else:
        # Normalize against early baseline window when available to avoid masking late shifts.
        base_len = max(2, len(deltas) // 2)
        base = deltas[:base_len]
        base_mean = float(np.mean(base))
        base_std = float(np.std(base))
        scale = base_std if base_std > 1e-9 else std
        z = (deltas - base_mean) / scale

    pos = 0.0
    neg = 0.0
    max_stat = 0.0
    for val in z:
        pos = max(0.0, pos + float(val) - k)
        neg = max(0.0, neg - float(val) - k)
        max_stat = max(max_stat, pos, neg)
    return max_stat >= h, round(float(max_stat), 4)


def evaluate_trend_metrics(
    channel_counts: dict[str, float],
    weekly_series: list[float],
    *,
    cusum_k: float = 0.5,
    cusum_h: float = 4.0,
) -> dict[str, Any]:
    """Compute orthogonal channel metrics, hype flag, baseline guard, and CUSUM stat."""
    attention = float(channel_counts.get("attention", 0.0))
    research = float(channel_counts.get("research", 0.0))
    dev_adoption = float(channel_counts.get("dev_adoption", 0.0))
    prod_adoption = float(channel_counts.get("prod_adoption", 0.0))

    total = attention + research + dev_adoption + prod_adoption
    shares = {
        "attention": round(attention / total, 4) if total > 0 else 0.0,
        "research": round(research / total, 4) if total > 0 else 0.0,
        "dev_adoption": round(dev_adoption / total, 4) if total > 0 else 0.0,
        "prod_adoption": round(prod_adoption / total, 4) if total > 0 else 0.0,
    }
    entropy = compute_shannon_entropy(
        {
            "attention": attention,
            "research": research,
            "dev_adoption": dev_adoption,
            "prod_adoption": prod_adoption,
        }
    )
    hype_dominated = shares["attention"] >= 0.75 and entropy < 0.85

    insufficient_baseline = len(weekly_series) < 8
    if insufficient_baseline:
        cusum_alert, cusum_stat = False, 0.0
    else:
        cusum_alert, cusum_stat = detect_cusum_changepoint(weekly_series, k=cusum_k, h=cusum_h)

    return {
        "attention_score": round(attention, 4),
        "research_score": round(research, 4),
        "dev_adoption_score": round(dev_adoption, 4),
        "prod_adoption_score": round(prod_adoption, 4),
        "entropy_bits": entropy,
        "hype_dominated": hype_dominated,
        "insufficient_baseline": insufficient_baseline,
        "cusum_alert": cusum_alert,
        "cusum_stat": cusum_stat,
        "breakdown_json": {
            "raw_counts": {
                "attention": attention,
                "research": research,
                "dev_adoption": dev_adoption,
                "prod_adoption": prod_adoption,
            },
            "channel_shares": shares,
            "entropy_bits": entropy,
            "hype_dominated": hype_dominated,
            "insufficient_baseline": insufficient_baseline,
            "cusum_stat": cusum_stat,
            "cusum_alert": cusum_alert,
            "history_weeks": len(weekly_series),
            "labels": {
                "attention": "HYPE_ATTENTION_NOT_ADOPTION",
                "research": "RESEARCH_VELOCITY",
                "dev_adoption": "ACTIVE_DEV_ADOPTION",
                "prod_adoption": "VERIFIED_PROD_ADOPTION",
            },
            "formula_version": FORMULA_VERSION,
        },
    }


async def compute_weekly_trends(
    pool: Pool,
    tenant_id: UUID | str,
    *,
    window_end: date | None = None,
) -> int:
    """Aggregate stored sources & claims per entity into 4-channel trend_signals."""
    tid = UUID(str(tenant_id))
    end_date = window_end or datetime.now(UTC).date()
    start_date = end_date - timedelta(days=7)
    win_start = datetime.combine(start_date, time.min, tzinfo=UTC)
    win_end = datetime.combine(end_date, time.max, tzinfo=UTC)

    inserted = 0
    async with tenant_transaction(pool, tid) as conn:
        ecur = await conn.execute(
            """
            SELECT id, canonical_name FROM entities
            WHERE merged_into_id IS NULL
            LIMIT 200
            """
        )
        entities = [(UUID(str(r[0])), str(r[1])) for r in await ecur.fetchall()]

        for entity_id, name in entities:
            # Count distinct clusters across orthogonal source channels.
            scur = await conn.execute(
                """
                SELECT
                    COUNT(DISTINCT s.corroboration_cluster_id)
                        FILTER (WHERE s.source_kind IN ('RSS', 'WEB', 'YOUTUBE')) AS att_cnt,
                    COUNT(DISTINCT s.corroboration_cluster_id)
                        FILTER (WHERE s.source_kind IN ('ARXIV', 'OPENALEX')) AS res_cnt,
                    COUNT(DISTINCT s.corroboration_cluster_id)
                        FILTER (WHERE s.source_kind = 'GITHUB') AS dev_cnt,
                    COUNT(DISTINCT s.corroboration_cluster_id)
                        FILTER (WHERE s.authority_tier = 1
                                AND s.source_kind IN ('PDF', 'MANUAL', 'ARXIV')) AS prod_cnt
                FROM claims c
                JOIN claim_evidence ce ON ce.claim_id = c.id AND ce.quote_verified = TRUE
                JOIN sources s ON s.id = ce.source_id
                WHERE c.subject_entity_id = %s
                  AND c.recorded_at <= %s
                """,
                (entity_id, win_end),
            )
            att, res, dev, prod = await scur.fetchone()
            counts = {
                "attention": float(att or 0),
                "research": float(res or 0),
                "dev_adoption": float(dev or 0),
                "prod_adoption": float(prod or 0),
            }

            hcur = await conn.execute(
                """
                SELECT mention_count FROM trend_signals
                WHERE topic_key = %s
                ORDER BY window_end ASC
                LIMIT 26
                """,
                (name,),
            )
            hist = [float(r[0]) for r in await hcur.fetchall()]
            total_mentions = sum(counts.values())
            hist.append(total_mentions)

            metrics = evaluate_trend_metrics(counts, hist)
            velocity = (hist[-1] - hist[-2]) if len(hist) >= 2 else 0.0

            await conn.execute(
                """
                INSERT INTO trend_signals (
                    tenant_id, entity_id, topic_key, window_start, window_end,
                    mention_count, velocity_score,
                    attention_score, research_score, dev_adoption_score, prod_adoption_score,
                    entropy_bits, hype_dominated, insufficient_baseline,
                    cusum_alert, cusum_stat, breakdown_json, metadata
                ) VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s::jsonb, '{}'::jsonb
                )
                """,
                (
                    tid,
                    entity_id,
                    name,
                    win_start,
                    win_end,
                    int(total_mentions),
                    round(velocity, 4),
                    metrics["attention_score"],
                    metrics["research_score"],
                    metrics["dev_adoption_score"],
                    metrics["prod_adoption_score"],
                    metrics["entropy_bits"],
                    metrics["hype_dominated"],
                    metrics["insufficient_baseline"],
                    metrics["cusum_alert"],
                    metrics["cusum_stat"],
                    json.dumps(metrics["breakdown_json"]),
                ),
            )
            inserted += 1
    return inserted


async def detect_research_gaps(
    pool: Pool,
    tenant_id: UUID | str,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Find high-signal entities with disputed claims/open questions and no reproductions."""
    tid = UUID(str(tenant_id))
    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            SELECT
                e.id,
                e.canonical_name,
                COUNT(DISTINCT c.id) FILTER (WHERE c.epistemic_status = 'DISPUTED') AS disputed_cnt,
                COUNT(DISTINCT c.id)
                    FILTER (WHERE c.epistemic_status = 'REPRODUCED_EMPIRICALLY') AS repro_cnt,
                COALESCE(MAX(ts.attention_score), 0) AS att_score,
                COALESCE(MAX(ts.dev_adoption_score), 0) AS dev_score
            FROM entities e
            LEFT JOIN claims c ON c.subject_entity_id = e.id AND c.superseded_at IS NULL
            LEFT JOIN trend_signals ts ON ts.entity_id = e.id
            WHERE e.merged_into_id IS NULL
            GROUP BY e.id, e.canonical_name
            HAVING COUNT(DISTINCT c.id)
                   FILTER (WHERE c.epistemic_status = 'REPRODUCED_EMPIRICALLY') = 0
               AND (
                   COUNT(DISTINCT c.id) FILTER (WHERE c.epistemic_status = 'DISPUTED') > 0
                   OR COALESCE(MAX(ts.attention_score), 0) > 0
                   OR COALESCE(MAX(ts.dev_adoption_score), 0) > 0
               )
            ORDER BY disputed_cnt DESC, att_score DESC, dev_score DESC
            LIMIT %s
            """,
            (limit,),
        )
        return [
            {
                "entity_id": str(r[0]),
                "entity_name": str(r[1]),
                "disputed_claims": int(r[2]),
                "reproduced_claims": int(r[3]),
                "attention_score": float(r[4]),
                "dev_adoption_score": float(r[5]),
            }
            for r in await cur.fetchall()
        ]
