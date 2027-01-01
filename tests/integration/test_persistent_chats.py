"""Integration tests for NEXUS v6.0 persistent Postgres chats, rehydration & RLS."""

from __future__ import annotations

import os
from uuid import UUID, uuid4

import httpx
import psycopg

from nexus.api.chat_store import PersistentChatStore
from nexus.api.main import create_app
from nexus.api.telegram import handle_telegram_update
from nexus.db.session import create_async_pool, tenant_transaction
from nexus.research.ram_index import IndexedSourceDoc, SessionEvidenceIndex

ADMIN_DSN = os.getenv(
    "DATABASE_URL_ADMIN",
    "postgresql://nexus_admin:nexus_dev_pass@localhost:5432/nexus",
)
APP_DSN = os.getenv(
    "DATABASE_URL_POOLED",
    "postgresql://nexus_app:nexus_app_pass@localhost:5432/nexus",
)


async def _create_tenant(slug_prefix: str) -> UUID:
    tid = uuid4()
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute(
            "INSERT INTO tenants (id, slug, display_name) VALUES (%s, %s, %s)",
            (tid, f"{slug_prefix}-{tid.hex[:8]}", f"Test {slug_prefix}"),
        )
        await conn.commit()
    return tid


async def _delete_tenant(tid: UUID) -> None:
    async with await psycopg.AsyncConnection.connect(ADMIN_DSN, prepare_threshold=None) as conn:
        await conn.execute("DELETE FROM tenants WHERE id = %s", (tid,))
        await conn.commit()


async def test_persistent_chat_lifecycle_and_rehydration() -> None:
    tenant_a = await _create_tenant("pc-a")
    pool = create_async_pool(APP_DSN, min_size=1, max_size=4)
    await pool.open()
    try:
        store = PersistentChatStore()
        sess = await store.create_session(pool, tenant_a, title="New Chat", channel="web")
        sid = sess["id"]

        await store.append_message(
            pool, tenant_a, sid, role="user", content_md="Explain pstack workflows"
        )
        mid = await store.append_message(
            pool,
            tenant_a,
            sid,
            role="assistant",
            content_md="## Summary\n\nVerified workflow [1].",
            route_mode="DEEP_DOSSIER",
            citations=[
                {
                    "index": 1,
                    "title": "pstack Talk",
                    "url": "https://example.com/pstack",
                    "domain": "example.com",
                    "source_kind": "YouTube",
                    "quote": "Verify artifacts live.",
                    "trust_label": "Verified Excerpt",
                    "coi_flag": False,
                    "read_mode": "youtube_transcript",
                }
            ],
            follow_ups=["How to adopt pstack in Python?"],
            meta_json={"platform_counts": {"YouTube": 1}, "agent_reach_hits": 2},
        )
        assert mid

        idx = SessionEvidenceIndex()
        idx.add_source(
            IndexedSourceDoc(
                source_id="src-1",
                url="https://example.com/pstack",
                title="pstack Talk",
                platform="YouTube",
                domain="example.com",
                full_text="pstack enforces live runtime verification before scaling agents.",
                read_mode="youtube_transcript",
            )
        )
        saved = await store.save_evidence_chunks(pool, tenant_a, sid, idx)
        assert saved >= 1

        # Clear hot cache to prove rehydration comes strictly from Postgres!
        store.clear_cache()
        rehydrated = await store.hydrate_evidence_index(pool, tenant_a, sid)
        assert rehydrated.source_count == 1
        hits = rehydrated.retrieve_for_angle("runtime verification pstack", top_k=2)
        assert hits and "runtime verification" in hits[0].text

        # API roundtrip: GET, PATCH, DELETE cascade.
        import json

        tok = f"pc-{uuid4().hex[:8]}"
        os.environ["NEXUS_API_KEYS_JSON"] = json.dumps({tok: str(tenant_a)})
        app = create_app(pool=pool)
        transport = httpx.ASGITransport(app=app)
        headers = {"X-NEXUS-KEY": tok}
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            g = await client.get(f"/api/v1/chats/{sid}", headers=headers)
            assert g.status_code == 200
            body = g.json()
            assert len(body["messages"]) == 2
            assert body["messages"][1]["follow_ups"] == ["How to adopt pstack in Python?"]
            assert body["messages"][1]["meta_json"]["agent_reach_hits"] == 2

            p = await client.patch(
                f"/api/v1/chats/{sid}",
                json={"title": "pstack Deep Dive", "pinned": True},
                headers=headers,
            )
            assert p.status_code == 200
            assert p.json()["title"] == "pstack Deep Dive"
            assert p.json()["pinned"] is True

            d = await client.delete(f"/api/v1/chats/{sid}", headers=headers)
            assert d.status_code == 200
            assert d.json()["deleted"] is True

            gone = await client.get(f"/api/v1/chats/{sid}", headers=headers)
            assert gone.status_code == 404
    finally:
        await pool.close()
        await _delete_tenant(tenant_a)


async def test_persistent_chats_strict_rls_isolation() -> None:
    tenant_a = await _create_tenant("rls-a")
    tenant_b = await _create_tenant("rls-b")
    pool = create_async_pool(APP_DSN, min_size=1, max_size=4)
    await pool.open()
    try:
        store = PersistentChatStore()
        sess = await store.create_session(pool, tenant_a, title="Secret Tenant A Chat")
        sid = sess["id"]
        await store.append_message(pool, tenant_a, sid, role="user", content_md="Private data")
        idx = SessionEvidenceIndex()
        idx.add_source(
            IndexedSourceDoc(
                source_id="s-a",
                url="https://example.com/private",
                title="Private Doc",
                platform="Web",
                domain="example.com",
                full_text="Secret Tenant A evidence content.",
            )
        )
        await store.save_evidence_chunks(pool, tenant_a, sid, idx)

        # Tenant B via non-superuser nexus_app MUST see 0 rows across all 3 tables.
        async with tenant_transaction(pool, tenant_b) as conn:
            for tbl in ("chat_sessions", "chat_messages", "chat_evidence_chunks"):
                sql = (
                    f"SELECT COUNT(*) FROM {tbl} WHERE session_id = %s"
                    if tbl != "chat_sessions"
                    else "SELECT COUNT(*) FROM chat_sessions WHERE id = %s"
                )
                cur = await conn.execute(sql, (UUID(sid),))
                assert int((await cur.fetchone())[0]) == 0
    finally:
        await pool.close()
        await _delete_tenant(tenant_a)
        await _delete_tenant(tenant_b)


async def test_telegram_update_dedup_and_persistent_session() -> None:
    tenant_a = await _create_tenant("tg-a")
    pool = create_async_pool(APP_DSN, min_size=1, max_size=4)
    await pool.open()
    try:
        store = PersistentChatStore()
        uid = 999888777 + int(uuid4().int % 100000)
        res1 = await handle_telegram_update(
            {"update_id": uid, "message": {"chat": {"id": 424242}, "text": "/new"}},
            pool=pool,
            gateway=None,
            tenant_id=tenant_a,
            chat_store=store,
            bot_token="",
            allowed_chat_id="424242",
        )
        assert res1["handled"] is True

        # Duplicate update_id MUST be ignored!
        res2 = await handle_telegram_update(
            {"update_id": uid, "message": {"chat": {"id": 424242}, "text": "/new"}},
            pool=pool,
            gateway=None,
            tenant_id=tenant_a,
            chat_store=store,
            bot_token="",
            allowed_chat_id="424242",
        )
        assert res2["handled"] is False
        assert res2["reason"] == "DUPLICATE_UPDATE"
    finally:
        await pool.close()
        await _delete_tenant(tenant_a)
