"""M4 multimodal tests: 5-video comparison DAG + selective PDF figure vision."""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

import fitz  # pymupdf
import psycopg
import pytest

from nexus.config import load_models_config
from nexus.db.session import create_async_pool, tenant_transaction
from nexus.gateway.adapters.fake import FakeProviderAdapter
from nexus.gateway.quota import sync_provider_buckets
from nexus.gateway.service import InferenceGateway
from nexus.multimodal.pdf_parser import parse_pdf_with_selective_vision
from nexus.multimodal.youtube import VideoMetadata, validate_video_timestamps
from nexus.retrieval.embedder import HashEmbedder
from nexus.workers.multimodal import run_video_comparison_dag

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


def test_validate_video_timestamps_strips_out_of_range() -> None:
    segs = [
        {"start_s": 0.0, "end_s": 30.0, "deep_link": "https://youtu.be/x?t=0"},
        {"start_s": 50.0, "end_s": 999.0, "deep_link": "https://youtu.be/x?t=50"},
    ]
    checked = validate_video_timestamps(segs, duration_sec=60.0)
    assert checked[0]["ts_verified"] is True
    assert "deep_link" in checked[0]
    assert checked[1]["ts_verified"] is False
    assert "deep_link" not in checked[1]


@pytest.mark.skipif(
    not _pg_available(),
    reason="PostgreSQL database not reachable at DATABASE_URL_ADMIN",
)
async def test_5_video_comparison_dag_and_zero_storage() -> None:
    tid = uuid4()
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, %s)",
            (tid, f"m4-{tid.hex[:8]}", "M4 Test"),
        )
        await conn.commit()

    pool = create_async_pool(APP_DSN, min_size=1, max_size=6)
    await pool.open()
    admin_pool = create_async_pool(ADMIN_DSN, min_size=1, max_size=2)
    await admin_pool.open()
    try:
        cfg = load_models_config()
        await sync_provider_buckets(admin_pool, cfg)
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                """
                UPDATE provider_buckets
                SET rpm_limit = 600, rpm_max_aimd = 600, rpm_burst = 20, rpm_tokens_avail = 20,
                    tpm_tokens_avail = tpm_limit, rpd_used = 0, retry_calls_used = 0,
                    media_sec_used = 0, inflight_count = 0,
                    circuit_state = 'CLOSED', is_disabled = FALSE, cooldown_until = NULL
                """
            )

        def _responder(provider_key: str, prompt: str) -> str:
            if "VideoKnowledgeRecord" in prompt:
                sid = prompt.split("source_id='", 1)[1].split("'", 1)[0]
                if "TRANSCRIPT_ONLY" in prompt:
                    return json.dumps(
                        {
                            "source_id": sid,
                            "coverage_mode": "TRANSCRIPT_ONLY",
                            "duration_sec": 300.0,
                            "segments": [
                                {
                                    "start_s": 0.0,
                                    "end_s": 120.0,
                                    "modality": "SPEECH",
                                    "summary": "Discussed architecture trade-offs.",
                                }
                            ],
                        }
                    )
                return json.dumps(
                    {
                        "source_id": sid,
                        "coverage_mode": "SAMPLED_FRAMES",
                        "duration_sec": 300.0,
                        "segments": [
                            {
                                "start_s": 10.0,
                                "end_s": 50.0,
                                "modality": "VISUAL_SLIDE",
                                "summary": "Benchmark chart comparing latency.",
                            }
                        ],
                    }
                )
            return "# Video Comparison\n\nCompared 5 videos with honest coverage modes."

        fake = FakeProviderAdapter(default_response=_responder)
        gw = InferenceGateway(pool, cfg, {k: fake for k in cfg.providers})

        videos = [
            (
                VideoMetadata(
                    video_id="vid_av_1",
                    url="https://www.youtube.com/watch?v=vid_av_1",
                    title="AV Video 1",
                    description="See https://arxiv.org/abs/2605.00001 and https://github.com/org/repo1",
                    duration_sec=300.0,
                ),
                None,
                True,
            ),
            (
                VideoMetadata(
                    video_id="vid_av_2",
                    url="https://www.youtube.com/watch?v=vid_av_2",
                    title="AV Video 2",
                    duration_sec=300.0,
                ),
                None,
                True,
            ),
            (
                VideoMetadata(
                    video_id="vid_tr_1",
                    url="https://www.youtube.com/watch?v=vid_tr_1",
                    title="Transcript Video 1",
                    duration_sec=300.0,
                ),
                "Full transcript discussing memory hierarchy.",
                False,
            ),
            (
                VideoMetadata(
                    video_id="vid_tr_2",
                    url="https://www.youtube.com/watch?v=vid_tr_2",
                    title="Transcript Video 2",
                    duration_sec=300.0,
                ),
                "Full transcript discussing token budgets.",
                False,
            ),
            (
                VideoMetadata(
                    video_id="vid_priv_1",
                    url="https://www.youtube.com/watch?v=vid_priv_1",
                    title="Private Video",
                    duration_sec=300.0,
                    is_private_or_unavailable=True,
                    failure_reason="privacyStatus=private",
                ),
                None,
                True,
            ),
        ]

        _, _, results = await run_video_comparison_dag(
            pool, gw, tid, videos, embedder=HashEmbedder()
        )
        assert len(results) == 5

        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute(
                "SELECT coverage_mode, COUNT(*) FROM media_processing_audit GROUP BY coverage_mode"
            )
            counts = {str(r[0]): int(r[1]) for r in await cur.fetchall()}
            assert counts.get("AUDIO_VISUAL_SAMPLED") == 2
            assert counts.get("TRANSCRIPT_ONLY") == 2
            assert counts.get("UNAVAILABLE") == 1

            # Description-linked arXiv / GitHub mentions created in entity_relations.
            rcur = await conn.execute(
                "SELECT COUNT(*) FROM entity_relations WHERE rel_type = 'mentions'"
            )
            assert int((await rcur.fetchone())[0]) >= 2

        # Zero .mp4/.webm files in workspace.
        root = Path(__file__).resolve().parents[2]
        media_files = list(root.rglob("*.mp4")) + list(root.rglob("*.webm"))
        assert media_files == []
    finally:
        await pool.close()
        await admin_pool.close()
        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tid,))
            await conn.commit()


@pytest.mark.skipif(
    not _pg_available(),
    reason="PostgreSQL database not reachable at DATABASE_URL_ADMIN",
)
async def test_selective_pdf_vision_only_rasterizes_figure_pages() -> None:
    tid = uuid4()
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, %s)",
            (tid, f"pdf-{tid.hex[:8]}", "PDF Test"),
        )
        await conn.commit()

    pool = create_async_pool(APP_DSN, min_size=1, max_size=4)
    await pool.open()
    admin_pool = create_async_pool(ADMIN_DSN, min_size=1, max_size=2)
    await admin_pool.open()
    try:
        cfg = load_models_config()
        await sync_provider_buckets(admin_pool, cfg)
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                """
                UPDATE provider_buckets
                SET rpm_tokens_avail = rpm_burst, tpm_tokens_avail = tpm_limit,
                    rpd_used = 0, inflight_count = 0,
                    circuit_state = 'CLOSED', is_disabled = FALSE, cooldown_until = NULL
                """
            )

        # Build a 3-page synthetic PDF in memory; ONLY page 2 has Figure 1.
        doc = fitz.open()
        p1 = doc.new_page()
        p1.insert_text((72, 72), "Introduction page with plain text only.")
        p2 = doc.new_page()
        p2.insert_text((72, 72), "Figure 1: Throughput comparison chart.")
        p2.draw_rect(fitz.Rect(72, 100, 250, 220), color=(0, 0, 1), fill=(0.8, 0.8, 1))
        p3 = doc.new_page()
        p3.insert_text((72, 72), "Conclusion page with plain text only.")
        pdf_bytes = doc.tobytes()
        doc.close()

        fake = FakeProviderAdapter(default_response="Bar chart showing 2x throughput.")
        gw = InferenceGateway(pool, cfg, {k: fake for k in cfg.providers})

        res = await parse_pdf_with_selective_vision(
            pdf_bytes, gateway=gw, tenant_id=tid, max_vision_pages=4, dpi=150
        )
        assert res["page_count"] == 3
        assert res["figure_page_indices"] == [1]
        assert res["rasterized_pages"] == 1
        assert len(res["vision_analyses"]) == 1
        assert fake.total_calls == 1
    finally:
        await pool.close()
        await admin_pool.close()
        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tid,))
            await conn.commit()
