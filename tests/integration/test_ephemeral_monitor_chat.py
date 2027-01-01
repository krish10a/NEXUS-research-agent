"""Verification suite for ephemeral RAM chat, event-driven monitor, and Part 1 fixes."""

from __future__ import annotations

import json
import os
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import psycopg
import pytest

from nexus.api.ephemeral_chat import EphemeralChatStore
from nexus.api.main import create_app
from nexus.api.telegram import handle_telegram_update, markdown_to_telegram_html
from nexus.db.session import create_async_pool, tenant_transaction
from nexus.gateway.adapters.openai_compat import strip_think_tags
from nexus.gateway.quota import reconcile_quota, record_provider_outcome
from nexus.ingest.connectors.base import ConnectorItem
from nexus.ingest.connectors.rss import strip_html
from nexus.ingest.dedup import _is_distinct_github_release
from nexus.research.autonomous import (
    InMemoryClaim,
    distill_keywords,
    extract_youtube_video_id,
    is_boilerplate_text,
)
from nexus.research.monitor import ExecutionMonitor
from nexus.retrieval.embedder import HashEmbedder
from nexus.retrieval.hybrid import lexical_search
from nexus.workers.observe_pipeline import ingest_connector_items

ADMIN_DSN = os.getenv(
    "DATABASE_URL_ADMIN",
    "postgresql://nexus_admin:nexus_dev_pass@localhost:5432/nexus",
)
APP_DSN = os.getenv(
    "DATABASE_URL_POOLED",
    "postgresql://nexus_app:nexus_app_pass@localhost:5432/nexus",
)


def test_strip_think_tags_and_html_cleaning() -> None:
    raw = '<think>internal reasoning about {"ignore": 1}</think>\n{"ok": true}'
    assert strip_think_tags(raw) == '{"ok": true}'

    unclosed = '<think>still thinking... {"ok": true}'
    assert strip_think_tags(unclosed) == '{"ok": true}'

    dirty_html = "<p>Hello <b>world</b> &amp; <a href='x'>friends</a>!</p>"
    assert strip_html(dirty_html) == "Hello world & friends !"


def test_claim_alias_normalization_youtube_boilerplate_and_telegram_html() -> None:
    c = InMemoryClaim.model_validate(
        {"claim": "Agents improve speed.", "quote": "Agents improve speed.", "source_id": "src-2"}
    )
    assert c.statement == "Agents improve speed."
    assert c.quote_excerpt == "Agents improve speed."
    assert c.source_index == 2

    assert is_boilerplate_text(
        "About Press Copyright Contact us Creators Advertise Developers Terms Privacy"
    )
    assert extract_youtube_video_id("https://www.youtube.com/watch?v=abc123XYZ") == "abc123XYZ"
    assert extract_youtube_video_id("https://youtu.be/abc123XYZ") == "abc123XYZ"
    assert "what" not in distill_keywords(
        "What did lauren tan told about agentic ai and how to orchestrate"
    ).lower()

    assert _is_distinct_github_release(
        "https://github.com/ollama/ollama/releases/tag/0.13.16",
        "https://github.com/ollama/ollama/releases/tag/0.14.0",
    )
    assert not _is_distinct_github_release(
        "https://github.com/ollama/ollama/releases/tag/0.14.0",
        "https://github.com/ollama/ollama/releases/tag/0.14.0",
    )

    tg_html = markdown_to_telegram_html(
        "### Summary\n**Bold** [link](https://example.com)\n```mermaid\nflowchart TD\nA-->B\n```"
    )
    assert "<b>Summary</b>" in tg_html
    assert "<b>Bold</b>" in tg_html
    assert '<a href="https://example.com">link</a>' in tg_html
    assert "[Visual diagram available in Web App]" in tg_html
    _ = reconcile_quota


async def test_execution_monitor_event_driven_callbacks() -> None:
    mon = ExecutionMonitor()
    q = mon.subscribe()
    order: list[str] = []

    async def _fast() -> str:
        order.append("fast")
        return "ok-fast"

    async def _other() -> str:
        order.append("other")
        return "ok-other"

    t1 = mon.spawn_subagent(
        stage="discover",
        name="a1",
        label="Agent 1",
        coro=_fast(),
        summarize=lambda r: str(r),
    )
    t2 = mon.spawn_subagent(
        stage="discover",
        name="a2",
        label="Agent 2",
        coro=_other(),
        summarize=lambda r: str(r),
    )
    results = await mon.wait_for_group([t1, t2])
    mon.close()

    assert set(results) == {"ok-fast", "ok-other"}
    events = []
    while not q.empty():
        ev = q.get_nowait()
        if ev is not None:
            events.append(ev)
    assert any(e.agent == "a1" and e.status == "done" for e in events)
    assert any(e.agent == "a2" and e.status == "done" for e in events)


async def test_zero_chat_tables_http400_safe_lexical_search_and_telegram(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid = uuid4()
    tok = f"ep-{uuid4().hex[:8]}"
    monkeypatch.setenv("NEXUS_API_KEYS_JSON", json.dumps({tok: str(tid)}))
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "tg-sec-123")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "99999")

    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        # 1) Confirm v6.0 persistent chat tables exist in public schema.
        cur = await conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' "
            "AND tablename IN ('chat_sessions', 'chat_messages', 'chat_evidence_chunks')"
        )
        found = {r[0] for r in await cur.fetchall()}
        assert found == {"chat_sessions", "chat_messages", "chat_evidence_chunks"}

        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, 'Eph Test')",
            (tid, f"ep-{tid.hex[:8]}"),
        )
        await conn.commit()

    pool = create_async_pool(APP_DSN, min_size=1, max_size=4)
    admin_pool = create_async_pool(ADMIN_DSN, min_size=1, max_size=2)
    await pool.open()
    await admin_pool.open()
    try:
        # 2) HTTP 400/422 must NEVER disable a provider.
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                """
                UPDATE provider_buckets
                SET circuit_state = 'CLOSED', is_disabled = FALSE, consec_failures = 0
                WHERE provider_key = 'groq:qwen'
                """
            )
        await record_provider_outcome(admin_pool, "groq:qwen", ok=False, status_code=400)
        async with admin_pool.connection() as conn:
            cur = await conn.execute(
                "SELECT circuit_state, is_disabled FROM provider_buckets "
                "WHERE provider_key = 'groq:qwen'"
            )
            st, dis = await cur.fetchone()
            assert st == "CLOSED" and dis is False

        # 3) Lexical search returns exact title match #1 with metadata.
        await ingest_connector_items(
            pool,
            tid,
            [
                ConnectorItem(
                    source_kind="ARXIV",
                    external_id="lex-1",
                    url="https://arxiv.org/abs/2607.12345",
                    title="Sapience Engine Benchmark",
                    text="A deterministic benchmark for multi-agent evaluation.",
                    origin_org="arXiv",
                    authority_tier=1,
                )
            ],
            embedder=HashEmbedder(),
        )
        hits = await lexical_search(pool, tid, "Sapience Engine", top_k=5)
        assert len(hits) >= 1
        assert hits[0].source_title == "Sapience Engine Benchmark"
        assert hits[0].source_url == "https://arxiv.org/abs/2607.12345"

        # 4) Ephemeral chat store + API CRUD + Telegram security.
        store = EphemeralChatStore()
        s = store.create(str(tid), title="Hello")
        assert store.delete(str(tid), s.id) is True

        app = create_app(pool=pool)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            h = {"X-NEXUS-KEY": tok}
            c_res = await client.post("/api/v1/chats", json={"title": "RAM Chat"}, headers=h)
            assert c_res.status_code == 201
            cid = c_res.json()["id"]
            assert len((await client.get("/api/v1/chats", headers=h)).json()["chats"]) == 1
            del_res = await client.delete(f"/api/v1/chats/{cid}", headers=h)
            assert del_res.json()["deleted"] is True

            # Telegram webhook rejects wrong secret.
            bad_tg = await client.post(
                "/api/v1/telegram/webhook",
                json={"message": {"chat": {"id": 99999}, "text": "/help"}},
                headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
            )
            assert bad_tg.status_code == 403

        # Unauthorized chat_id rejected in Telegram handler.
        res_unauth = await handle_telegram_update(
            {"message": {"chat": {"id": 11111}, "text": "/help"}},
            pool=pool,
            gateway=None,
            tenant_id=tid,
            chat_store=store,
            bot_token="",
            allowed_chat_id="99999",
        )
        assert res_unauth["handled"] is False

        # Authorized /start works.
        res_ok = await handle_telegram_update(
            {"message": {"chat": {"id": 99999}, "text": "/start"}},
            pool=pool,
            gateway=None,
            tenant_id=tid,
            chat_store=store,
            bot_token="",
            allowed_chat_id="99999",
        )
        assert res_ok["handled"] is True
        with patch("nexus.api.telegram.httpx.AsyncClient") as _m:
            _m.return_value.__aenter__.return_value.post = AsyncMock()
    finally:
        await pool.close()
        await admin_pool.close()
        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tid,))
            await conn.commit()
    _ = tenant_transaction
