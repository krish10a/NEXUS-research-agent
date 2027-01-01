"""M3 integration tests: cross-family audit, bi-temporal memory, graph, Deep Investigate."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest

from nexus.config import load_models_config
from nexus.db.session import create_async_pool, tenant_transaction
from nexus.evidence.memory import (
    diff_claims_between,
    merge_entities_reversible,
    query_claims_as_of,
    query_graph_neighbors,
    resolve_or_create_entity,
    supersede_claim,
)
from nexus.gateway.adapters.fake import FakeProviderAdapter
from nexus.gateway.quota import sync_provider_buckets
from nexus.gateway.service import InferenceGateway
from nexus.ingest.connectors.base import ConnectorItem
from nexus.retrieval.embedder import HashEmbedder
from nexus.workers.auditor import run_w4_auditor
from nexus.workers.investigate_pipeline import run_investigate_pipeline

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


async def _make_tenant_and_pools():
    tid = uuid4()
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, %s)",
            (tid, f"m3-{tid.hex[:8]}", "M3 Test"),
        )
        await conn.commit()

    pool = create_async_pool(APP_DSN, min_size=1, max_size=6)
    await pool.open()
    admin_pool = create_async_pool(ADMIN_DSN, min_size=1, max_size=2)
    await admin_pool.open()
    cfg = load_models_config()
    await sync_provider_buckets(admin_pool, cfg)
    async with admin_pool.connection() as conn, conn.transaction():
        await conn.execute(
            """
            UPDATE provider_buckets
            SET rpm_tokens_avail = rpm_burst, tpm_tokens_avail = tpm_limit,
                rpd_used = 0, retry_calls_used = 0, inflight_count = 0,
                circuit_state = 'CLOSED', is_disabled = FALSE, cooldown_until = NULL
            """
        )
    return tid, pool, admin_pool, cfg


async def _cleanup(tid, pool, admin_pool) -> None:
    await pool.close()
    await admin_pool.close()
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute("DELETE FROM tenants WHERE id = %s", (tid,))
        await conn.commit()


async def test_cross_family_audit_and_contradiction_flips_disputed() -> None:
    tid, pool, admin_pool, cfg = await _make_tenant_and_pools()
    try:
        async with tenant_transaction(pool, tid) as conn, conn.cursor() as cur:
            ent_id = await resolve_or_create_entity(cur, tid, "SYSTEM", "SparseAttention")
            src_a = uuid4()
            src_b = uuid4()
            await cur.execute(
                """
                INSERT INTO sources (
                    id, tenant_id, source_kind, canonical_url, title, content_hash, root_domain
                ) VALUES
                    (%s, %s, 'ARXIV', %s, 'Paper A', %s, 'arxiv.org'),
                    (%s, %s, 'RSS', %s, 'Blog B', %s, 'bench.org')
                """,
                (
                    src_a,
                    tid,
                    f"https://arxiv.org/abs/{src_a.hex[:8]}",
                    f"ha-{src_a.hex}",
                    src_b,
                    tid,
                    f"https://bench.org/{src_b.hex[:8]}",
                    f"hb-{src_b.hex}",
                ),
            )
            c_old = uuid4()
            c_new = uuid4()
            await cur.execute(
                """
                INSERT INTO claims (
                    id, tenant_id, subject_entity_id, predicate, statement,
                    epistemic_status, extracted_by_family
                ) VALUES
                    (%s, %s, %s, 'memory_effect', 'Reduces memory by 40 percent.',
                     'SOURCE_ATTRIBUTED', 'deepseek'),
                    (%s, %s, %s, 'memory_effect', 'Increases memory by 15 percent.',
                     'SOURCE_ATTRIBUTED', 'deepseek')
                """,
                (c_old, tid, ent_id, c_new, tid, ent_id),
            )
            await cur.execute(
                """
                INSERT INTO claim_evidence (
                    tenant_id, claim_id, source_id, quote_excerpt,
                    quote_verified, stance, modality
                ) VALUES
                    (%s, %s, %s, 'Reduces memory usage by forty percent on benchmarks.',
                     TRUE, 'SUPPORTS', 'TEXT'),
                    (%s, %s, %s, 'Increases memory usage by fifteen percent in serving.',
                     TRUE, 'SUPPORTS', 'TEXT')
                """,
                (tid, c_old, src_a, tid, c_new, src_b),
            )

        fake = FakeProviderAdapter(
            default_response=json.dumps(
                {
                    "entailed": True,
                    "conflict_classification": "TRUE_CONTRADICTION",
                    "condition_note": "Opposing memory outcomes",
                }
            )
        )
        gw = InferenceGateway(pool, cfg, {k: fake for k in cfg.providers})
        res = await run_w4_auditor(pool, gw, tid, [c_new])
        assert res["audited"] == 1
        assert res["contradictions"] == 1

        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute(
                "SELECT epistemic_status, audited_by_family FROM claims WHERE id = %s",
                (c_new,),
            )
            status, audited_fam = await cur.fetchone()
            assert status == "DISPUTED"
            assert audited_fam is not None
            assert audited_fam != "deepseek"

            qcur = await conn.execute("SELECT COUNT(*) FROM open_questions")
            assert int((await qcur.fetchone())[0]) == 1
    finally:
        await _cleanup(tid, pool, admin_pool)


async def test_bitemporal_supersession_diff_and_graph_traversal() -> None:
    tid, pool, admin_pool, _ = await _make_tenant_and_pools()
    try:
        t0 = datetime.now(UTC) - timedelta(seconds=5)
        async with tenant_transaction(pool, tid) as conn, conn.cursor() as cur:
            e1 = await resolve_or_create_entity(
                cur, tid, "MODEL", "NexusNet", external_key="gh:org/nexus"
            )
            e2 = await resolve_or_create_entity(cur, tid, "SYSTEM", "VectorDBEngine")
            e3 = await resolve_or_create_entity(cur, tid, "BENCHMARK", "MMLU")

            await cur.execute(
                """
                INSERT INTO entity_relations (
                    tenant_id, subject_entity_id, predicate, rel_type, object_entity_id
                ) VALUES
                    (%s, %s, 'evaluated_on', 'evaluated_on', %s),
                    (%s, %s, 'mentions', 'mentions', %s),
                    (%s, %s, 'cycle_back', 'cycle_back', %s)
                """,
                (tid, e1, e2, tid, e2, e3, tid, e3, e1),
            )

            await cur.execute(
                """
                INSERT INTO claims (
                    tenant_id, subject_entity_id, predicate, statement,
                    epistemic_status, extracted_by_family, recorded_at
                ) VALUES (
                    %s, %s, 'accuracy', 'NexusNet scores 70 on MMLU.',
                    'SOURCE_ATTRIBUTED', 'deepseek', clock_timestamp() - interval '2 seconds'
                )
                RETURNING id
                """,
                (tid, e1),
            )
            old_claim_id = (await cur.fetchone())[0]

            mid_ts = datetime.now(UTC) - timedelta(milliseconds=500)
            new_claim_id = await supersede_claim(
                cur,
                tid,
                old_claim_id,
                {"statement": "NexusNet scores 82 on MMLU.", "extracted_by_family": "qwen"},
            )

        t1 = datetime.now(UTC) + timedelta(seconds=2)
        past = await query_claims_as_of(pool, tid, mid_ts)
        now = await query_claims_as_of(pool, tid, t1)
        assert {c["id"] for c in past} == {str(old_claim_id)}
        assert {c["id"] for c in now} == {str(new_claim_id)}

        diff = await diff_claims_between(pool, tid, t0, t1)
        assert len(diff["added"]) >= 2
        assert len(diff["superseded"]) == 1

        # Reversible entity merge + cycle-safe graph traversal.
        assert await merge_entities_reversible(pool, tid, e2, e1)
        graph = await query_graph_neighbors(pool, tid, e1, max_depth=3)
        assert len(graph["nodes"]) == 3
        assert len(graph["edges"]) == 2
    finally:
        await _cleanup(tid, pool, admin_pool)


async def test_deep_investigate_full_and_partial_budget() -> None:
    tid, pool, admin_pool, cfg = await _make_tenant_and_pools()
    try:
        items = [
            ConnectorItem(
                source_kind="ARXIV",
                external_id="inv-1",
                url="https://arxiv.org/abs/2604.99999",
                title="Bi-Temporal Memory",
                text=(
                    "Bi-temporal memory preserves historical claim validity intervals "
                    "without overwriting superseded records."
                ),
                origin_org="arXiv",
                authority_tier=1,
            )
        ]

        def _responder(provider_key: str, prompt: str) -> str:
            if "PlanSpec" in prompt:
                rid = prompt.split("run_id='", 1)[1].split("'", 1)[0]
                return json.dumps(
                    {
                        "run_id": rid,
                        "subtasks": [
                            {
                                "task_key": "t1",
                                "task_class": "E1_HARVEST",
                                "objective": "Gather papers",
                                "dag_depth": 0,
                            }
                        ],
                    }
                )
            if "Extract factual claims" in prompt:
                sid = prompt.split("source_id='", 1)[1].split("'", 1)[0]
                return json.dumps(
                    {
                        "source_id": sid,
                        "claims": [
                            {
                                "statement": "Bi-temporal memory keeps history intact.",
                                "quote_excerpt": (
                                    "Bi-temporal memory preserves historical claim validity "
                                    "intervals"
                                ),
                            }
                        ],
                    }
                )
            if "AuditVerdict" in prompt:
                return json.dumps({"entailed": True, "conflict_classification": "NONE"})
            import re

            tags = re.findall(r"\[claim:[0-9a-f-]{36}\]", prompt)
            return f"# Report\n\nFinding {tags[0]}." if tags else "# Report"

        fake = FakeProviderAdapter(default_response=_responder)
        gw = InferenceGateway(pool, cfg, {k: fake for k in cfg.providers})

        run_id, _ = await run_investigate_pipeline(
            pool, gw, tid, "How does bi-temporal memory work?", items, embedder=HashEmbedder()
        )
        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute(
                "SELECT status, replan_count FROM research_runs WHERE id = %s",
                (run_id,),
            )
            st, replan = await cur.fetchone()
            assert st == "COMPLETED"
            assert replan <= 2

        # Tight token budget -> PARTIAL report with Coverage Gaps footer.
        partial_id, _ = await run_investigate_pipeline(
            pool,
            gw,
            tid,
            "Budget constrained query",
            items,
            token_budget=10,
            embedder=HashEmbedder(),
        )
        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute(
                "SELECT status FROM research_runs WHERE id = %s",
                (partial_id,),
            )
            assert (await cur.fetchone())[0] == "PARTIAL"
    finally:
        await _cleanup(tid, pool, admin_pool)
