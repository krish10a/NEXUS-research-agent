"""M5 integration suite: trends, Brier forecasts, sandbox security, backups, and M5 API RLS."""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet

from nexus.api.main import create_app
from nexus.db.session import create_async_pool, tenant_transaction
from nexus.experiments.ast_guard import SandboxSecurityError, validate_experiment_code
from nexus.experiments.runner import execute_template_isolated
from nexus.intelligence.forecasting import (
    create_forecast,
    get_calibration_summary,
    resolve_forecast,
)
from nexus.intelligence.trends import evaluate_trend_metrics
from nexus.ops.backup import create_encrypted_backup, restore_encrypted_backup
from nexus.ops.compact import run_compaction
from nexus.ops.notify import redact_secrets
from nexus.schemas.core import ForecastProposal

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


def test_trends_hype_insufficient_baseline_and_cusum_shift() -> None:
    # Single-channel spike with < 8 weeks -> hype_dominated=True, insufficient_baseline=True.
    short_eval = evaluate_trend_metrics(
        {"attention": 20.0, "research": 1.0, "dev_adoption": 0.0, "prod_adoption": 0.0},
        weekly_series=[1.0, 2.0, 3.0, 21.0],
    )
    assert short_eval["hype_dominated"] is True
    assert short_eval["insufficient_baseline"] is True
    assert short_eval["cusum_alert"] is False

    # Sustained 12-week regime shift -> insufficient_baseline=False, cusum_alert=True.
    series = [2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 4.0, 7.0, 11.0, 16.0, 22.0, 29.0]
    shift_eval = evaluate_trend_metrics(
        {"attention": 5.0, "research": 8.0, "dev_adoption": 7.0, "prod_adoption": 4.0},
        weekly_series=series,
    )
    assert shift_eval["insufficient_baseline"] is False
    assert shift_eval["hype_dominated"] is False
    assert shift_eval["cusum_alert"] is True


@pytest.mark.parametrize(
    "bad_code",
    [
        "import os\nos.system('whoami')",
        "import subprocess\nsubprocess.Popen(['ls'])",
        "import socket\nsocket.socket()",
        "eval('1+1')",
        "open('/etc/passwd').read()",
        "x = ().__class__.__bases__[0].__subclasses__()",
    ],
)
def test_sandbox_ast_guard_blocks_escapes(bad_code: str) -> None:
    with pytest.raises(SandboxSecurityError):
        validate_experiment_code(bad_code)


def test_sandbox_reproducibility_and_plotly_spec(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL_ADMIN", "postgresql://secret:pass@host/db")
    r1 = execute_template_isolated("embedding_recall", seed=42, params={"n_queries": 30, "k": 5})
    r2 = execute_template_isolated("embedding_recall", seed=42, params={"n_queries": 30, "k": 5})
    assert r1["metrics"] == r2["metrics"]
    assert r1["code_sha256"] == r2["code_sha256"]
    assert len(r1["chart_spec"]["data"]) >= 1


def test_redact_secrets_scrubs_credentials() -> None:
    raw = (
        "nvapi-ABCDEF123456 AIzaSy1234567890abcd gsk_abcdef1234567890 "
        "github_pat_1234567890ab postgresql://user:secret@localhost/db Bearer mytoken12345"
    )
    clean = redact_secrets(raw)
    assert "nvapi-ABCDEF" not in clean
    assert "AIzaSy123456" not in clean
    assert "gsk_abcdef12" not in clean
    assert "github_pat_12" not in clean
    assert "user:secret" not in clean
    assert "mytoken12345" not in clean


@pytest.mark.skipif(
    not _pg_available(),
    reason="PostgreSQL database not reachable at DATABASE_URL_ADMIN",
)
async def test_forecasts_compaction_backup_roundtrip_and_m5_api_rls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid_a = uuid4()
    tid_b = uuid4()
    tok_a = f"m5-a-{uuid4().hex[:8]}"
    tok_b = f"m5-b-{uuid4().hex[:8]}"
    monkeypatch.setenv("NEXUS_API_KEYS_JSON", json.dumps({tok_a: str(tid_a), tok_b: str(tid_b)}))

    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, 'M5A'), (%s, %s, 'M5B')",
            (tid_a, f"m5a-{tid_a.hex[:8]}", tid_b, f"m5b-{tid_b.hex[:8]}"),
        )
        await conn.commit()

    pool = create_async_pool(APP_DSN, min_size=1, max_size=6)
    await pool.open()
    admin_pool = create_async_pool(ADMIN_DSN, min_size=1, max_size=2)
    await admin_pool.open()
    try:
        # 1) Forecast create + resolve + Brier score verification.
        fid = await create_forecast(
            pool,
            tid_a,
            ForecastProposal(
                question_text="Will hybrid search outperform BM25 on recall benchmarks?",
                p_forecast=0.75,
                resolution_date=date.today() + timedelta(days=30),
            ),
        )
        resolved = await resolve_forecast(pool, tid_a, fid, outcome=1)
        assert resolved["brier_score"] == pytest.approx((0.75 - 1.0) ** 2, abs=1e-4)

        cal = await get_calibration_summary(pool, tid_a)
        assert cal["resolved_count"] == 1
        assert cal["calibration_ready"] is False

        # 2) Compaction runs cleanly.
        compact_res = await run_compaction(admin_pool, aggressive=False)
        assert compact_res["before_mb"] >= 0

        # 3) Encrypted backup + restore round-trip.
        key = Fernet.generate_key()
        backup_file = tmp_path / "nexus_backup.enc"
        manifest = await create_encrypted_backup(admin_pool, backup_file, key)
        assert manifest["total_rows"] >= 1

        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
            await conn.execute("DELETE FROM forecasts WHERE id = %s", (fid,))
            await conn.commit()

        restored = await restore_encrypted_backup(admin_pool, backup_file, key)
        assert restored["forecasts"] >= 1

        # 4) M5 FastAPI endpoints + cross-tenant RLS isolation.
        app = create_app(pool=pool)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            h_a = {"X-NEXUS-KEY": tok_a}
            h_b = {"X-NEXUS-KEY": tok_b}

            exp_res = await client.post(
                "/api/v1/experiments/run",
                json={"template_name": "repo_velocity", "seed": 7},
                headers=h_a,
            )
            assert exp_res.status_code == 201
            assert exp_res.json()["status"] == "COMPLETED"

            ea = await client.get("/api/v1/experiments", headers=h_a)
            eb = await client.get("/api/v1/experiments", headers=h_b)
            assert len(ea.json()["experiments"]) == 1
            assert len(eb.json()["experiments"]) == 0

            fa = await client.get("/api/v1/forecasts", headers=h_a)
            fb = await client.get("/api/v1/forecasts", headers=h_b)
            assert len(fa.json()["forecasts"]) == 1
            assert len(fb.json()["forecasts"]) == 0

            # Seed one trend signal for Tenant A to verify RLS on /trends.
            async with tenant_transaction(pool, tid_a) as conn:
                now = datetime.now(UTC)
                await conn.execute(
                    """
                    INSERT INTO trend_signals (
                        tenant_id, topic_key, window_start, window_end, mention_count
                    ) VALUES (%s, 'AlphaTopic', %s, %s, 5)
                    """,
                    (tid_a, now - timedelta(days=7), now),
                )
            assert len((await client.get("/api/v1/trends", headers=h_a)).json()["signals"]) == 1
            assert len((await client.get("/api/v1/trends", headers=h_b)).json()["signals"]) == 0

            cmp_res = await client.post(
                "/api/v1/ops/compact",
                json={"aggressive": False},
                headers=h_a,
            )
            assert cmp_res.status_code == 200
    finally:
        await pool.close()
        await admin_pool.close()
        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
            await conn.execute("DELETE FROM tenants WHERE id IN (%s, %s)", (tid_a, tid_b))
            await conn.commit()
