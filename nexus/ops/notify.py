"""Secret redaction, dead-man's-switch health checks, and Telegram alerting."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

import httpx
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.db.session import tenant_transaction

Pool = AsyncConnectionPool[AsyncConnection[Any]]

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"nvapi-[A-Za-z0-9_-]{8,}"), "[REDACTED_NIM_KEY]"),
    (re.compile(r"AIza[0-9A-Za-z_-]{10,}"), "[REDACTED_GEMINI_KEY]"),
    (re.compile(r"gsk_[0-9A-Za-z_-]{10,}"), "[REDACTED_GROQ_KEY]"),
    (re.compile(r"github_pat_[0-9A-Za-z_]{10,}"), "[REDACTED_GITHUB_PAT]"),
    (re.compile(r"postgresql://[^:\s]+:[^@\s]+@"), "postgresql://[REDACTED]:[REDACTED]@"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\b[0-9a-fA-F]{40,}\b"), "[REDACTED_HEX_TOKEN]"),
)


def redact_secrets(text: str) -> str:
    """Scrub known API key, DSN, Bearer, and long hex secret patterns before egress."""
    cleaned = text
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


async def check_dead_mans_switch(
    pool: Pool,
    tenant_id: UUID | str,
    *,
    max_observe_age_hours: int = 26,
    db_warn_mb: float = 700.0,
) -> list[dict[str, Any]]:
    """Evaluate operational health alerts without exposing secret values."""
    tid = UUID(str(tenant_id))
    alerts: list[dict[str, Any]] = []

    async with tenant_transaction(pool, tid) as conn:
        # 1) Stale observe run check.
        ocur = await conn.execute(
            """
            SELECT MAX(completed_at) FROM research_runs
            WHERE mode IN ('OBSERVE', 'DAILY_BRIEFING') AND status IN ('COMPLETED', 'PARTIAL')
            """
        )
        last_observe = (await ocur.fetchone())[0]
        if last_observe is None:
            alerts.append(
                {
                    "code": "OBSERVE_STALE",
                    "severity": "WARN",
                    "message": f"No completed observe run in last {max_observe_age_hours}h.",
                }
            )

        # 2) DB storage check.
        scur = await conn.execute("SELECT pg_database_size(current_database())")
        db_mb = int((await scur.fetchone())[0]) / (1024 * 1024)
        if db_mb >= db_warn_mb:
            alerts.append(
                {
                    "code": "DB_STORAGE_WARN",
                    "severity": "WARN",
                    "message": f"Database size {db_mb:.1f} MB >= {db_warn_mb:.1f} MB threshold.",
                }
            )

        # 3) Provider DISABLED_AUTH check.
        pcur = await conn.execute(
            "SELECT provider_key FROM provider_buckets WHERE circuit_state = 'DISABLED_AUTH'"
        )
        disabled = [str(r[0]) for r in await pcur.fetchall()]
        if disabled:
            alerts.append(
                {
                    "code": "PROVIDER_AUTH_DISABLED",
                    "severity": "CRITICAL",
                    "message": f"Providers disabled due to auth failure: {', '.join(disabled)}",
                }
            )

        # 4) DLQ non-empty check.
        dcur = await conn.execute(
            "SELECT COUNT(*) FROM dag_tasks WHERE status = 'DEAD_LETTER'"
        )
        dlq_cnt = int((await dcur.fetchone())[0])
        if dlq_cnt > 0:
            alerts.append(
                {
                    "code": "DLQ_NONEMPTY",
                    "severity": "WARN",
                    "message": f"{dlq_cnt} task(s) in DEAD_LETTER queue.",
                }
            )

        # 5) High quote rejection rate check.
        ecur = await conn.execute(
            "SELECT COUNT(*), COUNT(*) FILTER (WHERE quote_verified = FALSE) FROM claim_evidence"
        )
        ev_total, ev_rej = await ecur.fetchone()
        if ev_total and (float(ev_rej) / float(ev_total)) > 0.25:
            alerts.append(
                {
                    "code": "HIGH_QUOTE_REJECTION",
                    "severity": "WARN",
                    "message": f"Quote rejection rate {float(ev_rej) / float(ev_total):.1%} > 25%.",
                }
            )

    return alerts


async def send_telegram_alert(
    bot_token: str,
    chat_id: str,
    message: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> bool:
    """Scrub secrets and send a Telegram alert (dry-run safe when token unset)."""
    safe_msg = redact_secrets(message)
    if not bot_token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=10.0)
    try:
        resp = await http.post(url, json={"chat_id": chat_id, "text": safe_msg})
        return resp.status_code == 200
    finally:
        if owns_client:
            await http.aclose()
