"""Provider bucket sync, atomic Phase-1/Phase-2 quota RPCs, and circuit breakers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.config import ModelsConfig

Pool = AsyncConnectionPool[AsyncConnection[Any]]

_OPEN_COOLDOWNS: tuple[float, ...] = (60.0, 180.0, 600.0)


@dataclass(frozen=True)
class QuotaReservation:
    """Result of Phase-1 reserve_provider_quota RPC."""

    granted: bool
    retry_after_sec: float
    reason: str


async def sync_provider_buckets(pool: Pool, models_cfg: ModelsConfig) -> None:
    """Upsert provider_buckets from config/models.yaml preserving runtime counters."""
    async with pool.connection() as conn, conn.transaction():
        for key, cfg in models_cfg.providers.items():
            await conn.execute(
                """
                INSERT INTO provider_buckets (
                    provider_key, model_family, model_slug,
                    rpm_limit, rpm_max_aimd, rpm_burst, rpm_tokens_avail,
                    tpm_limit, tpm_tokens_avail, rpd_limit,
                    media_sec_limit, max_concurrency, max_concurrency_ceiling,
                    is_disabled
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (provider_key) DO UPDATE SET
                    model_family = EXCLUDED.model_family,
                    model_slug = EXCLUDED.model_slug,
                    rpm_limit = EXCLUDED.rpm_limit,
                    rpm_max_aimd = EXCLUDED.rpm_max_aimd,
                    rpm_burst = EXCLUDED.rpm_burst,
                    tpm_limit = EXCLUDED.tpm_limit,
                    rpd_limit = EXCLUDED.rpd_limit,
                    media_sec_limit = EXCLUDED.media_sec_limit,
                    max_concurrency_ceiling = EXCLUDED.max_concurrency_ceiling,
                    updated_at = clock_timestamp()
                """,
                (
                    key,
                    cfg.family,
                    cfg.model,
                    cfg.rpm_limit,
                    cfg.rpm_max_aimd,
                    cfg.rpm_burst,
                    float(cfg.rpm_burst),
                    cfg.tpm_limit,
                    float(cfg.tpm_limit),
                    cfg.rpd_limit,
                    cfg.media_sec_limit,
                    cfg.max_concurrency,
                    cfg.max_concurrency,
                    not cfg.enabled,
                ),
            )


async def reserve_quota(
    pool: Pool,
    provider_key: str,
    lane: str,
    est_tokens: int,
    est_media_sec: int = 0,
    is_retry: bool = False,
) -> QuotaReservation:
    """Execute short Phase-1 quota reservation micro-transaction (<2ms)."""
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT granted, retry_after_sec, reason "
            "FROM reserve_provider_quota(%s::text, %s::text, %s::int, %s::int, %s::boolean)",
            (
                str(provider_key),
                str(lane),
                int(est_tokens),
                int(est_media_sec),
                bool(is_retry),
            ),
        )
        row = await cur.fetchone()
        assert row is not None
        return QuotaReservation(
            granted=bool(row[0]),
            retry_after_sec=float(row[1]),
            reason=str(row[2]),
        )


async def reconcile_quota(
    pool: Pool,
    provider_key: str,
    est_tokens: int,
    actual_tokens: int,
    cooldown_sec: float | None = None,
) -> None:
    """Execute Phase-2 quota reconciliation after external HTTP call completes."""
    cd_val: float | None = float(cooldown_sec) if cooldown_sec is not None else None
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "SELECT reconcile_provider_quota(%s::text, %s::int, %s::int, %s::numeric)",
            (str(provider_key), int(est_tokens), int(actual_tokens), cd_val),
        )


async def record_provider_outcome(
    pool: Pool,
    provider_key: str,
    *,
    ok: bool,
    status_code: int | None = None,
    is_rate_limit: bool = False,
    cooldown_sec: float | None = None,
) -> None:
    """Update provider circuit breaker and AIMD concurrency state."""
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            """
            SELECT circuit_state, consec_failures, open_trip_count,
                   aimd_clean_calls, max_concurrency, max_concurrency_ceiling
            FROM provider_buckets
            WHERE provider_key = %s
            FOR UPDATE
            """,
            (provider_key,),
        )
        row = await cur.fetchone()
        if row is None:
            return
        (
            circuit_state,
            consec_failures,
            open_trip_count,
            aimd_clean_calls,
            max_conc,
            max_conc_ceil,
        ) = (
            str(row[0]),
            int(row[1]),
            int(row[2]),
            int(row[3]),
            int(row[4]),
            int(row[5]),
        )

        # ONLY genuine 401/403 auth failures disable a provider permanently.
        if status_code in (401, 403):
            await conn.execute(
                """
                UPDATE provider_buckets
                SET circuit_state = 'DISABLED_AUTH',
                    is_disabled = TRUE,
                    consec_failures = consec_failures + 1,
                    updated_at = clock_timestamp()
                WHERE provider_key = %s
                """,
                (provider_key,),
            )
            return

        # Never trip or disable circuit on client request errors (400/422).
        if status_code in (400, 422):
            return

        if ok:
            new_clean = aimd_clean_calls + 1
            new_conc = max_conc
            if new_clean >= 20:
                new_clean = 0
                new_conc = min(max_conc_ceil, max_conc + 1)
            await conn.execute(
                """
                UPDATE provider_buckets
                SET circuit_state = 'CLOSED',
                    consec_failures = 0,
                    open_trip_count = CASE
                        WHEN circuit_state = 'HALF_OPEN' THEN 0
                        ELSE open_trip_count
                    END,
                    aimd_clean_calls = %s,
                    max_concurrency = %s,
                    updated_at = clock_timestamp()
                WHERE provider_key = %s
                """,
                (new_clean, new_conc, provider_key),
            )
            return

        if is_rate_limit:
            new_conc = max(1, max_conc // 2)
            delay = max(0.5, float(cooldown_sec or 5.0))
            await conn.execute(
                """
                UPDATE provider_buckets
                SET max_concurrency = %s,
                    aimd_clean_calls = 0,
                    cooldown_until = GREATEST(
                        COALESCE(cooldown_until, clock_timestamp()),
                        clock_timestamp() + make_interval(secs => %s)
                    ),
                    updated_at = clock_timestamp()
                WHERE provider_key = %s
                """,
                (new_conc, delay, provider_key),
            )
            return

        # Transport / 5xx error.
        new_failures = consec_failures + 1
        if new_failures >= 5 or circuit_state == "HALF_OPEN":
            trip_idx = min(open_trip_count, len(_OPEN_COOLDOWNS) - 1)
            cd = _OPEN_COOLDOWNS[trip_idx]
            await conn.execute(
                """
                UPDATE provider_buckets
                SET circuit_state = 'OPEN',
                    consec_failures = %s,
                    open_trip_count = open_trip_count + 1,
                    aimd_clean_calls = 0,
                    max_concurrency = GREATEST(1, max_concurrency / 2),
                    cooldown_until = clock_timestamp() + make_interval(secs => %s),
                    updated_at = clock_timestamp()
                WHERE provider_key = %s
                """,
                (new_failures, cd, provider_key),
            )
        else:
            await conn.execute(
                """
                UPDATE provider_buckets
                SET consec_failures = %s,
                    aimd_clean_calls = 0,
                    updated_at = clock_timestamp()
                WHERE provider_key = %s
                """,
                (new_failures, provider_key),
            )


async def transition_expired_open_circuits(pool: Pool) -> int:
    """Move OPEN buckets whose cooldown has elapsed to HALF_OPEN for probing."""
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            """
            UPDATE provider_buckets
            SET circuit_state = 'HALF_OPEN',
                updated_at = clock_timestamp()
            WHERE circuit_state = 'OPEN'
              AND cooldown_until IS NOT NULL
              AND cooldown_until <= clock_timestamp()
            """
        )
        return cur.rowcount or 0
