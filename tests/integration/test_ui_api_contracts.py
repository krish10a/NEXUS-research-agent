"""UI <-> API contract and GitHub OAuth allow-list integration tests."""

from __future__ import annotations

import json
import os
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import psycopg
import pytest

from nexus.api.auth import create_csrf_state_token
from nexus.api.main import create_app
from nexus.db.session import create_async_pool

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


async def test_github_oauth_allowlist_and_ui_contracts(monkeypatch: pytest.MonkeyPatch) -> None:
    tid = uuid4()
    monkeypatch.setenv("NEXUS_DEFAULT_TENANT_ID", str(tid))
    monkeypatch.setenv("ALLOWED_GITHUB_LOGIN", "krish10a")
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("SESSION_SECRET", "super-strong-test-secret-32-bytes!!")
    monkeypatch.setenv("CRON_SECRET", "test-cron-secret")

    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, 'OAuth Test')",
            (tid, f"oa-{tid.hex[:8]}"),
        )
        await conn.commit()

    pool = create_async_pool(APP_DSN, min_size=1, max_size=4)
    await pool.open()
    try:
        app = create_app(pool=pool)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1) /auth/me unauthenticated
            me = await client.get("/api/v1/auth/me")
            assert me.status_code == 200
            assert me.json()["authenticated"] is False
            assert me.json()["oauth_configured"] is True

            # 2) Heartbeat requires CRON_SECRET
            assert (await client.get("/api/v1/ops/heartbeat")).status_code == 401
            hb = await client.get(
                "/api/v1/ops/heartbeat",
                headers={"Authorization": "Bearer test-cron-secret"},
            )
            assert hb.status_code == 200
            assert hb.json()["ok"] is True

            # 3) Non-krish10a GitHub login rejected with 403
            state = create_csrf_state_token()

            class _FakeResp:
                def __init__(self, status_code: int, payload: dict) -> None:
                    self.status_code = status_code
                    self._payload = payload

                def json(self) -> dict:
                    return self._payload

            with patch("nexus.api.main.httpx.AsyncClient") as mock_cls:
                inst = mock_cls.return_value.__aenter__.return_value
                inst.post = AsyncMock(
                    return_value=_FakeResp(200, {"access_token": "gho_fake"})
                )
                inst.get = AsyncMock(
                    return_value=_FakeResp(200, {"login": "intruder", "id": 999})
                )
                r_bad = await client.get(
                    f"/api/v1/auth/github/callback?code=abc&state={state}",
                    cookies={"nexus_oauth_state": state},
                )
                assert r_bad.status_code == 403

            # 4) Allowed krish10a login sets signed cookie and unlocks /api/v1/claims
            with patch("nexus.api.main.httpx.AsyncClient") as mock_cls:
                inst = mock_cls.return_value.__aenter__.return_value
                inst.post = AsyncMock(
                    return_value=_FakeResp(200, {"access_token": "gho_ok"})
                )
                inst.get = AsyncMock(
                    return_value=_FakeResp(200, {"login": "krish10a", "id": 12345})
                )
                r_ok = await client.get(
                    f"/api/v1/auth/github/callback?code=abc&state={state}",
                    cookies={"nexus_oauth_state": state},
                    follow_redirects=False,
                )
                assert r_ok.status_code == 302
                assert "nexus_session" in r_ok.cookies

                session_cookie = {"nexus_session": r_ok.cookies["nexus_session"]}
                me_ok = await client.get("/api/v1/auth/me", cookies=session_cookie)
                assert me_ok.json()["authenticated"] is True
                assert me_ok.json()["login"] == "krish10a"

                # Verify all UI endpoints return 200 with session cookie
                for path in (
                    "/api/v1/briefings/latest",
                    "/api/v1/runs",
                    "/api/v1/claims",
                    "/api/v1/sources",
                    "/api/v1/watchlists",
                    "/api/v1/trends?window_days=30",
                    "/api/v1/forecasts",
                    "/api/v1/experiments",
                    "/api/v1/ops/health",
                ):
                    res = await client.get(path, cookies=session_cookie)
                    assert res.status_code == 200, f"{path} returned {res.status_code}: {res.text}"
    finally:
        await pool.close()
        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tid,))
            await conn.commit()
    _ = json
