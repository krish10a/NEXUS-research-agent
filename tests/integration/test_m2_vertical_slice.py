"""M2 integration & vertical-slice verification suite."""

from __future__ import annotations

import json
import os
from uuid import uuid4

import psycopg
import pytest

from nexus.config import load_models_config
from nexus.db.session import create_async_pool, tenant_transaction
from nexus.evidence.firewall import (
    CitationAuditError,
    admit_extracted_claims,
    compile_and_audit_citations,
    recompute_epistemic_status,
)
from nexus.gateway.adapters.fake import FakeProviderAdapter
from nexus.gateway.quota import sync_provider_buckets
from nexus.gateway.service import InferenceGateway
from nexus.ingest.connectors.base import ConnectorItem
from nexus.ingest.http_safe import SSRFBlockedError, validate_url_ssrf
from nexus.retrieval.embedder import HashEmbedder
from nexus.schemas.core import ExtractedClaim, ExtractionBatchOutput
from nexus.workers.observe_pipeline import ingest_connector_items, run_daily_briefing_pipeline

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


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "file:///etc/passwd",
        "http://localhost:5432/",
    ],
)
async def test_ssrf_firewall_blocks_dangerous_urls(bad_url: str) -> None:
    with pytest.raises(SSRFBlockedError):
        await validate_url_ssrf(bad_url)


@pytest.mark.skipif(
    not _pg_available(),
    reason="PostgreSQL database not reachable at DATABASE_URL_ADMIN",
)
async def test_syndication_anti_amplification_corroboration_and_dispute() -> None:
    tid = uuid4()
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, %s)",
            (tid, f"syn-{tid.hex[:8]}", "Syndication Test"),
        )
        await conn.commit()

    pool = create_async_pool(APP_DSN, min_size=1, max_size=4)
    await pool.open()
    embedder = HashEmbedder()
    try:
        shared_text = (
            "Sparse attention reduces inference memory usage by forty percent on long sequences "
            "as detailed in https://arxiv.org/abs/2601.12345."
        )
        items = [
            ConnectorItem(
                source_kind="ARXIV",
                external_id="orig",
                url="https://arxiv.org/abs/2601.12345",
                title="Sparse Attention Paper",
                text=shared_text,
                origin_org="arXiv",
                authority_tier=1,
            )
        ] + [
            ConnectorItem(
                source_kind="RSS",
                external_id=f"blog-{i}",
                url=f"https://reblog{i}.example.com/sparse-attention",
                title=f"Coverage {i}",
                text=shared_text,
                origin_org=f"Blog {i}",
                authority_tier=2,
            )
            for i in range(7)
        ]
        source_ids = await ingest_connector_items(pool, tid, items, embedder=embedder)
        assert len(source_ids) == 8

        # All 8 sources must share ONE corroboration_cluster_id.
        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute("SELECT DISTINCT corroboration_cluster_id FROM sources")
            clusters = await cur.fetchall()
            assert len(clusters) == 1

        # Admit supporting evidence from multiple blogs in the SAME cluster.
        statement = "Sparse attention reduces inference memory usage by forty percent."
        quote = "Sparse attention reduces inference memory usage by forty percent on long sequences"
        for sid in source_ids:
            batch = ExtractionBatchOutput(
                source_id=sid,
                claims=[
                    ExtractedClaim(statement=statement, quote_excerpt=quote, stance="SUPPORTS")
                ],
            )
            admitted, rejected = await admit_extracted_claims(
                pool, tid, batch, extracted_by_family="deepseek"
            )
            assert admitted == 1 and rejected == 0

        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute("SELECT id, epistemic_status, indep_cluster_count FROM claims")
            cid, status, count = await cur.fetchone()
            assert count == 1
            assert status == "SOURCE_ATTRIBUTED"

        # Add a 2nd independent domain & cluster -> INDEPENDENTLY_CORROBORATED.
        indep_item = ConnectorItem(
            source_kind="RSS",
            external_id="indep-lab",
            url="https://independent-bench.org/eval-sparse",
            title="Independent Benchmark Report",
            text=(
                "Our standalone hardware benchmark confirmed memory savings around forty percent "
                "using completely independent kernels and datasets."
            ),
            origin_org="IndependentBench",
            authority_tier=1,
        )
        indep_ids = await ingest_connector_items(pool, tid, [indep_item], embedder=embedder)
        indep_batch = ExtractionBatchOutput(
            source_id=indep_ids[0],
            claims=[
                ExtractedClaim(
                    statement=statement,
                    quote_excerpt=(
                        "standalone hardware benchmark confirmed memory savings "
                        "around forty percent"
                    ),
                    stance="SUPPORTS",
                )
            ],
        )
        await admit_extracted_claims(pool, tid, indep_batch, extracted_by_family="qwen")
        assert await recompute_epistemic_status(pool, tid, cid) == "INDEPENDENTLY_CORROBORATED"

        # Add contradicting independent evidence -> DISPUTED.
        contra_item = ConnectorItem(
            source_kind="RSS",
            external_id="contra-lab",
            url="https://skeptic-lab.edu/repro-fail",
            title="Failed Reproduction Note",
            text=(
                "In our testing on multi-tenant serving clusters memory usage actually increased "
                "due to block table fragmentation and cache overhead."
            ),
            origin_org="SkepticLab",
            authority_tier=1,
        )
        contra_ids = await ingest_connector_items(pool, tid, [contra_item], embedder=embedder)
        async with tenant_transaction(pool, tid) as conn:
            await conn.execute(
                """
                INSERT INTO claim_evidence (
                    tenant_id, claim_id, source_id, quote_excerpt,
                    quote_verified, stance, modality, coi_flag
                ) VALUES (%s, %s, %s, %s, TRUE, 'CONTRADICTS', 'TEXT', FALSE)
                """,
                (
                    tid,
                    cid,
                    contra_ids[0],
                    "memory usage actually increased due to block table fragmentation",
                ),
            )
        assert await recompute_epistemic_status(pool, tid, cid) == "DISPUTED"
    finally:
        await pool.close()
        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tid,))
            await conn.commit()


@pytest.mark.skipif(
    not _pg_available(),
    reason="PostgreSQL database not reachable at DATABASE_URL_ADMIN",
)
async def test_verbatim_quote_gate_and_citation_compiler() -> None:
    tid = uuid4()
    other_tid = uuid4()
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, 'T1'), (%s, %s, 'T2')",
            (tid, f"vq1-{tid.hex[:8]}", other_tid, f"vq2-{other_tid.hex[:8]}"),
        )
        await conn.commit()

    pool = create_async_pool(APP_DSN, min_size=1, max_size=4)
    await pool.open()
    try:
        item = ConnectorItem(
            source_kind="ARXIV",
            external_id="vq-src",
            url="https://arxiv.org/abs/2602.00001",
            title="Quote Test",
            text=(
                "PostgreSQL row level security enforces tenant isolation "
                "inside the database engine."
            ),
            origin_org="arXiv",
            authority_tier=1,
        )
        [sid] = await ingest_connector_items(pool, tid, [item], embedder=HashEmbedder())

        batch = ExtractionBatchOutput(
            source_id=sid,
            claims=[
                ExtractedClaim(
                    statement="Postgres RLS enforces tenant isolation.",
                    quote_excerpt="PostgreSQL row level security enforces tenant isolation",
                ),
                ExtractedClaim(
                    statement="Fabricated claim with fake quote.",
                    quote_excerpt="Quantum unicorns double GPU throughput in zero milliseconds.",
                ),
            ],
        )
        admitted, rejected = await admit_extracted_claims(
            pool, tid, batch, extracted_by_family="deepseek"
        )
        assert admitted == 1
        assert rejected == 1

        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute("SELECT id FROM claims")
            real_claim_id = str((await cur.fetchone())[0])

        # Valid citation passes and appends Coverage, Modality & Gaps.
        out_md = await compile_and_audit_citations(
            pool,
            tid,
            f"Summary finding [claim:{real_claim_id}].",
            sources_scanned=1,
            rejected_quotes=1,
            models_used=["nim:primary"],
        )
        assert "## Coverage, Modality & Gaps" in out_md

        # Fabricated UUID fails audit.
        with pytest.raises(CitationAuditError):
            await compile_and_audit_citations(pool, tid, f"Bad cite [claim:{uuid4()}].")
    finally:
        await pool.close()
        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
            await conn.execute("DELETE FROM tenants WHERE id IN (%s, %s)", (tid, other_tid))
            await conn.commit()


@pytest.mark.skipif(
    not _pg_available(),
    reason="PostgreSQL database not reachable at DATABASE_URL_ADMIN",
)
async def test_end_to_end_daily_briefing_vertical_slice_and_degraded_mode() -> None:
    tid = uuid4()
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, %s)",
            (tid, f"vs-{tid.hex[:8]}", "Vertical Slice"),
        )
        await conn.commit()

    pool = create_async_pool(APP_DSN, min_size=1, max_size=6)
    await pool.open()
    admin_pool = create_async_pool(ADMIN_DSN, min_size=1, max_size=2)
    await admin_pool.open()
    embedder = HashEmbedder()
    try:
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

        items = [
            ConnectorItem(
                source_kind="ARXIV",
                external_id="vs-1",
                url="https://arxiv.org/abs/2603.11111",
                title="Deterministic Control Planes",
                text=(
                    "Deterministic PostgreSQL control planes eliminate silent orchestration loops "
                    "and preserve strict auditability across worker restarts."
                ),
                origin_org="arXiv",
                authority_tier=1,
            )
        ]

        # 1) Full Daily Briefing slice via FakeProviderAdapter.
        def _responder(provider_key: str, prompt: str) -> str:
            if "Extract factual claims" in prompt:
                # Pull source_id from prompt text.
                marker = "source_id='"
                sid = prompt.split(marker, 1)[1].split("'", 1)[0]
                return json.dumps(
                    {
                        "source_id": sid,
                        "claims": [
                            {
                                "statement": "Deterministic Postgres control planes prevent loops.",
                                "quote_excerpt": (
                                    "Deterministic PostgreSQL control planes eliminate silent "
                                    "orchestration loops"
                                ),
                            }
                        ],
                    }
                )
            # Synthesizer cites whatever claim tag appears in prompt.
            import re

            tags = re.findall(r"\[claim:[0-9a-f-]{36}\]", prompt)
            return f"# Daily Briefing\n\nKey takeaway {tags[0]}." if tags else "# Daily Briefing"

        fake = FakeProviderAdapter(default_response=_responder)
        gw = InferenceGateway(pool, cfg, {k: fake for k in cfg.providers})

        run_id, stats = await run_daily_briefing_pipeline(
            pool, gw, tid, items, embedder=embedder
        )
        assert stats["completed"] == 3
        assert fake.total_calls <= 6

        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute(
                "SELECT content_json FROM artifacts "
                "WHERE run_id = %s AND artifact_type = 'DAILY_BRIEFING_REPORT'",
                (run_id,),
            )
            rep = (await cur.fetchone())[0]
            assert "## Coverage, Modality & Gaps" in rep["report_markdown"]

        # 2) Degraded 0-provider mode still ingests & indexes Tier-0 chunks cleanly.
        items2 = [
            ConnectorItem(
                source_kind="RSS",
                external_id="deg-1",
                url="https://example.org/degraded-mode-post",
                title="Degraded Mode Test",
                text="Local Tier-0 ingestion continues cleanly even when all cloud LLMs are down.",
                origin_org="Example",
                authority_tier=2,
            )
        ]
        _, deg_stats = await run_daily_briefing_pipeline(
            pool, None, tid, items2, embedder=embedder
        )
        assert deg_stats["completed"] == 1
    finally:
        await pool.close()
        await admin_pool.close()
        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tid,))
            await conn.commit()
