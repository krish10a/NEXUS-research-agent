"""Integration tests for the 9-step Central Inference Gateway."""

from __future__ import annotations

import asyncio
import json
import os
from uuid import uuid4

import psycopg
import pytest
from pydantic import BaseModel

from nexus.config import load_models_config
from nexus.control_plane.dag import create_run
from nexus.db.session import create_async_pool
from nexus.gateway.adapters.fake import FakeProviderAdapter, FakeScriptStep
from nexus.gateway.errors import BudgetExhaustedError, CircuitOpenError
from nexus.gateway.quota import sync_provider_buckets
from nexus.gateway.service import InferenceGateway
from nexus.schemas.core import GatewayRequest

ADMIN_DSN = os.getenv(
    "DATABASE_URL_ADMIN",
    "postgresql://nexus_admin:nexus_dev_pass@localhost:5432/nexus",
)
APP_DSN = os.getenv(
    "DATABASE_URL_POOLED",
    "postgresql://nexus_app:nexus_app_pass@localhost:5432/nexus",
)


def _pg_available() -> bool:
    try:
        with psycopg.connect(ADMIN_DSN, connect_timeout=2, prepare_threshold=None):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _pg_available(),
    reason="PostgreSQL database not reachable at DATABASE_URL_ADMIN",
)


class SimpleOut(BaseModel):
    answer: str
    count: int


async def _setup_env(default_response: str = '{"answer": "ok", "count": 1}'):
    tid = uuid4()
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, %s)",
            (tid, f"gw-{tid.hex[:8]}", "GW Test"),
        )
        await conn.commit()

    pool = create_async_pool(APP_DSN, min_size=2, max_size=10)
    await pool.open()
    admin_pool = create_async_pool(ADMIN_DSN, min_size=1, max_size=2)
    await admin_pool.open()

    cfg = load_models_config()
    await sync_provider_buckets(admin_pool, cfg)
    # Reset buckets cleanly for deterministic tests.
    async with admin_pool.connection() as conn, conn.transaction():
        await conn.execute(
            """
            UPDATE provider_buckets
            SET rpm_tokens_avail = rpm_burst,
                tpm_tokens_avail = tpm_limit,
                rpd_used = 0,
                retry_calls_used = 0,
                media_sec_used = 0,
                inflight_count = 0,
                circuit_state = 'CLOSED',
                is_disabled = FALSE,
                cooldown_until = NULL,
                consec_failures = 0,
                open_trip_count = 0
            """
        )

    fake = FakeProviderAdapter(default_response=default_response)
    adapters = {k: fake for k in cfg.providers}
    gw = InferenceGateway(pool, cfg, adapters, singleflight_poll_sec=0.05)
    return tid, pool, admin_pool, cfg, fake, gw


async def _teardown_env(tid, pool, admin_pool) -> None:
    await pool.close()
    await admin_pool.close()
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute("DELETE FROM tenants WHERE id = %s", (tid,))
        await conn.commit()


async def test_gateway_cache_hit_and_singleflight_coalescing() -> None:
    tid, pool, admin_pool, _, fake, gw = await _setup_env()
    try:
        fake.queue_step(
            FakeScriptStep(
                content=json.dumps({"answer": "coalesced", "count": 42}),
                latency_sec=0.15,
            )
        )
        req = GatewayRequest(
            tenant_id=tid,
            task_class="batch_extract",
            prompt="Unique coalescing prompt",
            est_tokens=100,
        )
        results = await asyncio.gather(
            *[gw.invoke(req, response_model=SimpleOut) for _ in range(5)]
        )
        assert fake.total_calls == 1
        assert all(r.parsed_json == {"answer": "coalesced", "count": 42} for r in results)
        assert sum(1 for r in results if r.cache_hit) == 4

        # Subsequent call is pure cache hit -> 0 extra provider calls.
        cached = await gw.invoke(req, response_model=SimpleOut)
        assert cached.cache_hit is True
        assert fake.total_calls == 1
    finally:
        await _teardown_env(tid, pool, admin_pool)


async def test_gateway_privacy_gate_and_cross_family_audit() -> None:
    tid, pool, admin_pool, _cfg, _fake, gw = await _setup_env()
    try:
        # Private request routes ONLY to local:ollama.
        priv_req = GatewayRequest(
            tenant_id=tid,
            task_class="batch_extract",
            sensitivity="PRIVATE",
            prompt="Secret local memo",
            est_tokens=100,
        )
        with pytest.raises(CircuitOpenError):
            # batch_extract route does not include local:ollama; must fail closed.
            await gw.invoke(priv_req)

        # Cross-family audit excludes glm -> skips nim:glm_flash, routes to another family.
        audit_req = GatewayRequest(
            tenant_id=tid,
            task_class="triage",
            exclude_model_family="glm",
            prompt="Audit this claim across families",
            est_tokens=100,
        )
        resp = await gw.invoke(audit_req)
        assert resp.model_family != "glm"

        # Private-only task class routes to local:ollama (even when enabled in test).
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE provider_buckets SET is_disabled = FALSE "
                "WHERE provider_key = 'local:ollama'"
            )
        local_req = GatewayRequest(
            tenant_id=tid,
            task_class="private_only",
            sensitivity="PRIVATE",
            prompt="Strictly local inference",
            est_tokens=100,
        )
        local_resp = await gw.invoke(local_req)
        assert local_resp.provider_key == "local:ollama"
    finally:
        await _teardown_env(tid, pool, admin_pool)


async def test_gateway_deterministic_repair_and_budgeted_retry() -> None:
    tid, pool, admin_pool, _, fake, gw = await _setup_env()
    try:
        # Markdown-wrapped JSON with trailing comma repaired deterministically (1 call total).
        fake.queue_step(FakeScriptStep(content='```json\n{"answer": "fixed", "count": 7,}\n```'))
        r1 = await gw.invoke(
            GatewayRequest(tenant_id=tid, task_class="triage", prompt="p1", est_tokens=100),
            response_model=SimpleOut,
        )
        assert r1.parsed_json == {"answer": "fixed", "count": 7}
        assert fake.total_calls == 1

        # Schema error triggers exactly 1 budgeted repair retry.
        fake.queue_step(FakeScriptStep(content='{"answer": "missing_count"}'))
        fake.queue_step(FakeScriptStep(content='{"answer": "repaired", "count": 9}'))
        r2 = await gw.invoke(
            GatewayRequest(tenant_id=tid, task_class="triage", prompt="p2", est_tokens=100),
            response_model=SimpleOut,
        )
        assert r2.parsed_json == {"answer": "repaired", "count": 9}
        assert fake.total_calls == 3
    finally:
        await _teardown_env(tid, pool, admin_pool)


async def test_gateway_401_disables_auth_and_budget_exhaustion() -> None:
    tid, pool, admin_pool, _, fake, gw = await _setup_env()
    try:
        fake.queue_auth_error(401, provider_key="nim:glm_flash")
        resp = await gw.invoke(
            GatewayRequest(tenant_id=tid, task_class="triage", prompt="auth-test", est_tokens=100)
        )
        assert resp.provider_key == "nim:inkling_small"

        async with admin_pool.connection() as conn:
            cur = await conn.execute(
                "SELECT circuit_state, is_disabled FROM provider_buckets "
                "WHERE provider_key = 'nim:glm_flash'"
            )
            row = await cur.fetchone()
            assert row[0] == "DISABLED_AUTH"
            assert row[1] is True

        run_id = await create_run(pool, tid, "TEST", "budget-test", token_budget=50)
        with pytest.raises(BudgetExhaustedError):
            await gw.invoke(
                GatewayRequest(
                    tenant_id=tid,
                    run_id=run_id,
                    task_class="triage",
                    prompt="over budget",
                    est_tokens=200,
                )
            )
    finally:
        await _teardown_env(tid, pool, admin_pool)
