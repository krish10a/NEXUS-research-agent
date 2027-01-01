"""Strictly ephemeral RAM-only chat session store (zero DB tables, zero disk writes)."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from nexus.research.ram_index import SessionEvidenceIndex


@dataclass
class EphemeralMessage:
    role: str
    content: str
    citations: list[dict[str, Any]] = field(default_factory=list)
    timeline: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


@dataclass
class EphemeralSession:
    id: str
    tenant_id: str
    title: str
    channel: str = "web"
    messages: list[EphemeralMessage] = field(default_factory=list)
    index: SessionEvidenceIndex = field(default_factory=SessionEvidenceIndex)
    updated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


class EphemeralChatStore:
    """In-memory LRU store capped at max_sessions (zero database persistence)."""

    def __init__(self, max_sessions: int = 30) -> None:
        self._max_sessions = max_sessions
        self._sessions: OrderedDict[str, EphemeralSession] = OrderedDict()

    def create(
        self,
        tenant_id: str,
        *,
        title: str = "New Chat",
        channel: str = "web",
        session_id: str | None = None,
    ) -> EphemeralSession:
        sid = session_id or uuid4().hex[:12]
        sess = EphemeralSession(id=sid, tenant_id=tenant_id, title=title, channel=channel)
        self._sessions[sid] = sess
        self._sessions.move_to_end(sid)
        while len(self._sessions) > self._max_sessions:
            self._sessions.popitem(last=False)
        return sess

    def list_for_tenant(self, tenant_id: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for sess in reversed(self._sessions.values()):
            if sess.tenant_id != tenant_id:
                continue
            out.append(
                {
                    "id": sess.id,
                    "title": sess.title,
                    "channel": sess.channel,
                    "message_count": len(sess.messages),
                    "updated_at": sess.updated_at,
                }
            )
        return out

    def get(self, tenant_id: str, session_id: str) -> EphemeralSession | None:
        sess = self._sessions.get(session_id)
        if sess is None or sess.tenant_id != tenant_id:
            return None
        self._sessions.move_to_end(session_id)
        return sess

    def delete(self, tenant_id: str, session_id: str) -> bool:
        sess = self._sessions.get(session_id)
        if sess is None or sess.tenant_id != tenant_id:
            return False
        del self._sessions[session_id]
        return True

    def clear_tenant(self, tenant_id: str) -> int:
        to_del = [sid for sid, s in self._sessions.items() if s.tenant_id == tenant_id]
        for sid in to_del:
            del self._sessions[sid]
        return len(to_del)
