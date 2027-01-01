"""Persistent PostgreSQL-backed ChatGPT-style store with RLS and hot evidence cache."""

from __future__ import annotations

import json
from collections import OrderedDict
from typing import Any
from uuid import UUID, uuid4

from nexus.db.session import tenant_transaction
from nexus.ingest.dedup import extract_root_domain
from nexus.research.ram_index import IndexedSourceDoc, SessionEvidenceIndex


def _safe_uuid(value: str | UUID | None) -> UUID | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except ValueError:
        return None


class PersistentChatStore:
    """Postgres-backed persistent chat store with bounded LRU RAM cache for indices."""

    def __init__(self, *, max_cached_indices: int = 24) -> None:
        self._max_cached = max_cached_indices
        self._index_cache: OrderedDict[str, SessionEvidenceIndex] = OrderedDict()

    def clear_cache(self) -> None:
        """Drop all warm RAM evidence indices (useful for tests proving DB hydration)."""
        self._index_cache.clear()

    def _cache_key(self, tenant_id: UUID, session_id: UUID) -> str:
        return f"{tenant_id}:{session_id}"

    async def list_sessions(
        self,
        pool: Any,
        tenant_id: UUID,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        async with tenant_transaction(pool, tenant_id) as conn:
            cur = await conn.execute(
                """
                SELECT s.id, s.title, s.channel, s.external_chat_id, s.pinned,
                       s.created_at, s.updated_at,
                       (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.id) AS cnt,
                       (SELECT LEFT(m.content_md, 120) FROM chat_messages m
                        WHERE m.session_id = s.id ORDER BY m.created_at DESC LIMIT 1) AS preview
                FROM chat_sessions s
                ORDER BY s.pinned DESC, s.updated_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            rows = await cur.fetchall()
        return [
            {
                "id": str(r[0]),
                "title": str(r[1]),
                "channel": str(r[2]),
                "external_chat_id": str(r[3]) if r[3] else None,
                "pinned": bool(r[4]),
                "created_at": r[5].isoformat() if r[5] else None,
                "updated_at": r[6].isoformat() if r[6] else None,
                "message_count": int(r[7] or 0),
                "last_preview": str(r[8]) if r[8] else "",
            }
            for r in rows
        ]

    async def create_session(
        self,
        pool: Any,
        tenant_id: UUID,
        *,
        title: str = "New Chat",
        channel: str = "web",
        external_chat_id: str | None = None,
        session_id: str | UUID | None = None,
    ) -> dict[str, Any]:
        sid = _safe_uuid(session_id) or uuid4()
        clean_title = (title or "New Chat").strip()[:120] or "New Chat"
        async with tenant_transaction(pool, tenant_id) as conn:
            cur = await conn.execute(
                """
                INSERT INTO chat_sessions (id, tenant_id, title, channel, external_chat_id)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET updated_at = NOW()
                RETURNING id, title, channel, external_chat_id, pinned, created_at, updated_at
                """,
                (sid, tenant_id, clean_title, channel, external_chat_id),
            )
            r = await cur.fetchone()
        return {
            "id": str(r[0]),
            "title": str(r[1]),
            "channel": str(r[2]),
            "external_chat_id": str(r[3]) if r[3] else None,
            "pinned": bool(r[4]),
            "created_at": r[5].isoformat() if r[5] else None,
            "updated_at": r[6].isoformat() if r[6] else None,
            "message_count": 0,
            "last_preview": "",
        }

    async def get_or_create_telegram_session(
        self,
        pool: Any,
        tenant_id: UUID,
        external_chat_id: str,
        *,
        title: str = "Telegram Research",
    ) -> dict[str, Any]:
        async with tenant_transaction(pool, tenant_id) as conn:
            cur = await conn.execute(
                """
                SELECT id, title, channel, external_chat_id, pinned, created_at, updated_at
                FROM chat_sessions
                WHERE channel = 'telegram' AND external_chat_id = %s
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (external_chat_id,),
            )
            r = await cur.fetchone()
        if r is not None:
            return {
                "id": str(r[0]),
                "title": str(r[1]),
                "channel": str(r[2]),
                "external_chat_id": str(r[3]) if r[3] else None,
                "pinned": bool(r[4]),
                "created_at": r[5].isoformat() if r[5] else None,
                "updated_at": r[6].isoformat() if r[6] else None,
            }
        return await self.create_session(
            pool,
            tenant_id,
            title=title[:56],
            channel="telegram",
            external_chat_id=external_chat_id,
        )

    async def get_session_with_messages(
        self,
        pool: Any,
        tenant_id: UUID,
        session_id: str | UUID,
    ) -> dict[str, Any] | None:
        sid = _safe_uuid(session_id)
        if sid is None:
            return None
        async with tenant_transaction(pool, tenant_id) as conn:
            scur = await conn.execute(
                """
                SELECT id, title, channel, external_chat_id, pinned, created_at, updated_at
                FROM chat_sessions
                WHERE id = %s
                """,
                (sid,),
            )
            sr = await scur.fetchone()
            if sr is None:
                return None

            mcur = await conn.execute(
                """
                SELECT id, role, content_md, route_mode, status,
                       monitor_events, citations, sources_used, follow_ups,
                       meta_json, created_at
                FROM chat_messages
                WHERE session_id = %s
                ORDER BY created_at ASC
                """,
                (sid,),
            )
            mrows = await mcur.fetchall()

        return {
            "id": str(sr[0]),
            "title": str(sr[1]),
            "channel": str(sr[2]),
            "external_chat_id": str(sr[3]) if sr[3] else None,
            "pinned": bool(sr[4]),
            "created_at": sr[5].isoformat() if sr[5] else None,
            "updated_at": sr[6].isoformat() if sr[6] else None,
            "messages": [
                {
                    "id": str(m[0]),
                    "role": str(m[1]),
                    "content_md": str(m[2]),
                    "route_mode": str(m[3]) if m[3] else None,
                    "status": str(m[4]),
                    "monitor_events": list(m[5] or []),
                    "citations": list(m[6] or []),
                    "sources_used": list(m[7] or []),
                    "follow_ups": list(m[8] or []),
                    "meta_json": dict(m[9] or {}),
                    "created_at": m[10].isoformat() if m[10] else None,
                }
                for m in mrows
            ],
        }

    async def update_session(
        self,
        pool: Any,
        tenant_id: UUID,
        session_id: str | UUID,
        *,
        title: str | None = None,
        pinned: bool | None = None,
    ) -> dict[str, Any] | None:
        sid = _safe_uuid(session_id)
        if sid is None:
            return None
        sets: list[str] = ["updated_at = NOW()"]
        params: list[Any] = []
        if title is not None:
            sets.append("title = %s")
            params.append(title.strip()[:120] or "New Chat")
        if pinned is not None:
            sets.append("pinned = %s")
            params.append(bool(pinned))
        params.append(sid)
        async with tenant_transaction(pool, tenant_id) as conn:
            cur = await conn.execute(
                f"""
                UPDATE chat_sessions
                SET {', '.join(sets)}
                WHERE id = %s
                RETURNING id, title, channel, external_chat_id, pinned, created_at, updated_at
                """,
                tuple(params),
            )
            r = await cur.fetchone()
        if r is None:
            return None
        return {
            "id": str(r[0]),
            "title": str(r[1]),
            "channel": str(r[2]),
            "external_chat_id": str(r[3]) if r[3] else None,
            "pinned": bool(r[4]),
            "created_at": r[5].isoformat() if r[5] else None,
            "updated_at": r[6].isoformat() if r[6] else None,
        }

    async def delete_session(
        self,
        pool: Any,
        tenant_id: UUID,
        session_id: str | UUID,
    ) -> bool:
        sid = _safe_uuid(session_id)
        if sid is None:
            return False
        async with tenant_transaction(pool, tenant_id) as conn:
            cur = await conn.execute("DELETE FROM chat_sessions WHERE id = %s", (sid,))
            deleted = (cur.rowcount or 0) > 0
        self._index_cache.pop(self._cache_key(tenant_id, sid), None)
        return deleted

    async def append_message(
        self,
        pool: Any,
        tenant_id: UUID,
        session_id: str | UUID,
        *,
        role: str,
        content_md: str,
        route_mode: str | None = None,
        status: str = "done",
        monitor_events: list[dict[str, Any]] | None = None,
        citations: list[dict[str, Any]] | None = None,
        sources_used: list[dict[str, Any]] | None = None,
        follow_ups: list[str] | None = None,
        meta_json: dict[str, Any] | None = None,
    ) -> str:
        sid = _safe_uuid(session_id)
        if sid is None:
            raise ValueError("Invalid session_id UUID")
        mid = uuid4()
        async with tenant_transaction(pool, tenant_id) as conn:
            await conn.execute(
                """
                INSERT INTO chat_messages (
                    id, tenant_id, session_id, role, content_md, route_mode, status,
                    monitor_events, citations, sources_used, follow_ups, meta_json
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb
                )
                """,
                (
                    mid,
                    tenant_id,
                    sid,
                    role,
                    content_md,
                    route_mode,
                    status,
                    json.dumps(monitor_events or []),
                    json.dumps(citations or []),
                    json.dumps(sources_used or []),
                    json.dumps(follow_ups or []),
                    json.dumps(meta_json or {}),
                ),
            )
            await conn.execute(
                "UPDATE chat_sessions SET updated_at = NOW() WHERE id = %s",
                (sid,),
            )
        return str(mid)

    async def save_evidence_chunks(
        self,
        pool: Any,
        tenant_id: UUID,
        session_id: str | UUID,
        index: SessionEvidenceIndex,
    ) -> int:
        sid = _safe_uuid(session_id)
        if sid is None or not index.chunks:
            return 0
        async with tenant_transaction(pool, tenant_id) as conn:
            ecur = await conn.execute(
                "SELECT source_url, chunk_index FROM chat_evidence_chunks WHERE session_id = %s",
                (sid,),
            )
            existing = {(str(r[0]), int(r[1])) for r in await ecur.fetchall()}
            inserted = 0
            for idx_pos, ch in enumerate(index.chunks):
                key = (ch.url, idx_pos)
                if key in existing:
                    continue
                await conn.execute(
                    """
                    INSERT INTO chat_evidence_chunks (
                        tenant_id, session_id, source_url, source_title,
                        platform, read_mode, chunk_index, locator, content
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        tenant_id,
                        sid,
                        ch.url,
                        ch.title,
                        ch.platform,
                        ch.read_mode,
                        idx_pos,
                        ch.section_label,
                        ch.text,
                    ),
                )
                inserted += 1
        self._put_cached_index(tenant_id, sid, index)
        return inserted

    async def hydrate_evidence_index(
        self,
        pool: Any,
        tenant_id: UUID,
        session_id: str | UUID,
    ) -> SessionEvidenceIndex:
        sid = _safe_uuid(session_id)
        if sid is None:
            return SessionEvidenceIndex()
        ck = self._cache_key(tenant_id, sid)
        cached = self._index_cache.get(ck)
        if cached is not None:
            self._index_cache.move_to_end(ck)
            return cached

        idx = SessionEvidenceIndex()
        async with tenant_transaction(pool, tenant_id) as conn:
            cur = await conn.execute(
                """
                SELECT source_url, source_title, platform, read_mode, content
                FROM chat_evidence_chunks
                WHERE session_id = %s
                ORDER BY source_url ASC, chunk_index ASC
                """,
                (sid,),
            )
            rows = await cur.fetchall()

        grouped: dict[str, dict[str, Any]] = {}
        for url, title, platform, read_mode, content in rows:
            u = str(url)
            if u not in grouped:
                grouped[u] = {
                    "title": str(title),
                    "platform": str(platform),
                    "read_mode": str(read_mode),
                    "parts": [],
                }
            grouped[u]["parts"].append(str(content))

        for i, (u, info) in enumerate(grouped.items()):
            idx.add_source(
                IndexedSourceDoc(
                    source_id=f"pg:{sid}:{i}",
                    url=u,
                    title=info["title"],
                    platform=info["platform"],
                    domain=extract_root_domain(u),
                    full_text="\n\n".join(info["parts"]),
                    read_mode=info["read_mode"],
                )
            )

        self._put_cached_index(tenant_id, sid, idx)
        return idx

    def _put_cached_index(
        self, tenant_id: UUID, session_id: UUID, index: SessionEvidenceIndex
    ) -> None:
        ck = self._cache_key(tenant_id, session_id)
        self._index_cache[ck] = index
        self._index_cache.move_to_end(ck)
        while len(self._index_cache) > self._max_cached:
            self._index_cache.popitem(last=False)

    async def claim_telegram_update(self, pool: Any, update_id: int) -> bool:
        """Atomically record Telegram update_id; returns False if already processed."""
        async with pool.connection() as conn:
            cur = await conn.execute(
                """
                INSERT INTO telegram_updates (update_id)
                VALUES (%s)
                ON CONFLICT (update_id) DO NOTHING
                RETURNING update_id
                """,
                (int(update_id),),
            )
            return await cur.fetchone() is not None
