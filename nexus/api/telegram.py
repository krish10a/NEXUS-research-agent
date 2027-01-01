"""Two-way Telegram bot handler with HTML formatting and event-driven live progress."""

from __future__ import annotations

import asyncio
import html
import json
import os
import re
import time
from typing import Any
from uuid import UUID

import httpx

from nexus.api.chat_store import PersistentChatStore
from nexus.api.ephemeral_chat import EphemeralChatStore
from nexus.research.monitor import ExecutionMonitor
from nexus.research.swarm import OrchestratorAgent

MAX_TG_LEN = 3900
_MERMAID_BLOCK_RE = re.compile(r"```mermaid\s.*?```", re.DOTALL | re.IGNORECASE)
_VISUAL_BLOCK_RE = re.compile(r"```nexus-visual\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_CHART_BLOCK_RE = re.compile(r"```nexus-chart\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_CODE_BLOCK_RE = re.compile(r"```(?:[a-zA-Z0-9_-]*)\n?(.*?)```", re.DOTALL)
_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.*)$", re.MULTILINE)
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")


def _visual_to_summary(raw_json: str) -> str:
    try:
        data = json.loads(raw_json.strip())
    except Exception:
        return "[Visual summary available in Web App]"
    title = str(data.get("title") or "Snapshot")
    items = data.get("items") or []
    lines = [f"**{title}**"]
    for it in items[:8]:
        if isinstance(it, dict):
            label = str(it.get("label") or it.get("title") or "").strip()
            val = str(it.get("value") or it.get("detail") or it.get("summary") or "").strip()
            if label or val:
                lines.append(f"• {label}: {val}" if (label and val) else f"• {label or val}")
    return "\n".join(lines) if len(lines) > 1 else "[Visual summary available in Web App]"


def _chart_to_summary(raw_json: str) -> str:
    try:
        data = json.loads(raw_json.strip())
    except Exception:
        return "[Chart available in Web App]"
    title = str(data.get("title") or "Chart")
    labels = data.get("labels") or []
    series = data.get("series") or []
    first_vals = series[0].get("values", []) if series and isinstance(series[0], dict) else []
    lines = [f"**{title}**"]
    for lbl, val in list(zip(labels, first_vals, strict=False))[:10]:
        lines.append(f"• {lbl}: {val}")
    return "\n".join(lines) if len(lines) > 1 else "[Chart available in Web App]"


def markdown_to_telegram_html(md: str) -> str:
    """Convert Markdown to safe Telegram HTML, turning visual/chart/mermaid blocks into text."""
    text = _MERMAID_BLOCK_RE.sub("[Visual diagram available in Web App]", md)
    text = _VISUAL_BLOCK_RE.sub(lambda m: _visual_to_summary(m.group(1)), text)
    text = _CHART_BLOCK_RE.sub(lambda m: _chart_to_summary(m.group(1)), text)

    # Preserve links and code spans using placeholders before escaping HTML.
    placeholders: dict[str, str] = {}
    counter = 0

    def _stash(value: str) -> str:
        nonlocal counter
        key = f"\x00PH{counter}\x00"
        counter += 1
        placeholders[key] = value
        return key

    text = _CODE_BLOCK_RE.sub(
        lambda m: _stash(f"<pre>{html.escape(m.group(1).strip())}</pre>"),
        text,
    )
    text = _INLINE_CODE_RE.sub(lambda m: _stash(f"<code>{html.escape(m.group(1))}</code>"), text)
    text = _LINK_RE.sub(
        lambda m: _stash(
            f'<a href="{html.escape(m.group(2), quote=True)}">{html.escape(m.group(1))}</a>'
        ),
        text,
    )

    escaped = html.escape(text, quote=False)
    escaped = _HEADING_RE.sub(r"<b>\1</b>", escaped)
    escaped = _BOLD_RE.sub(r"<b>\1</b>", escaped)
    escaped = _ITALIC_RE.sub(r"<i>\1</i>", escaped)

    for key, val in placeholders.items():
        escaped = escaped.replace(key, val)
    return escaped


def _chunk_text(text: str, limit: int = MAX_TG_LEN) -> list[str]:
    """Split long dossiers cleanly along ## section headings under Telegram's limit."""
    if len(text) <= limit:
        return [text]
    sections = re.split(r"\n(?=(?:<b>|## ))", text)
    chunks: list[str] = []
    current = ""
    for sec in sections:
        if len(current) + len(sec) + 1 <= limit:
            current = f"{current}\n{sec}".strip() if current else sec
            continue
        if current:
            chunks.append(current)
            current = ""
        remaining = sec
        while len(remaining) > limit:
            split_at = remaining.rfind("\n", 0, limit)
            if split_at <= limit // 3:
                split_at = limit
            chunks.append(remaining[:split_at])
            remaining = remaining[split_at:].lstrip("\n")
        current = remaining
    if current:
        chunks.append(current)
    return chunks


async def _tg_call(
    http: httpx.AsyncClient,
    bot_token: str,
    method: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    r = await http.post(url, json=payload, timeout=15.0)
    try:
        return r.json()
    except Exception:
        return {"ok": False}


async def _send_markdown(
    http: httpx.AsyncClient,
    token: str,
    chat_id: str,
    md: str,
) -> None:
    html_text = markdown_to_telegram_html(md)
    for chunk in _chunk_text(html_text):
        res = await _tg_call(
            http,
            token,
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )
        if not res.get("ok"):
            # Fallback to plain text if Telegram rejects any HTML fragment.
            await _tg_call(
                http,
                token,
                "sendMessage",
                {"chat_id": chat_id, "text": md[:MAX_TG_LEN], "disable_web_page_preview": True},
            )


async def handle_telegram_update(
    update: dict[str, Any],
    *,
    pool: Any,
    gateway: Any,
    tenant_id: UUID,
    chat_store: EphemeralChatStore | PersistentChatStore,
    bot_token: str | None = None,
    allowed_chat_id: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Process a single Telegram update with strict chat_id allow-list and live progress."""
    token = (bot_token if bot_token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
    allowed = (
        allowed_chat_id if allowed_chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "")
    ).strip()

    msg = update.get("message") or {}
    chat_id = str((msg.get("chat") or {}).get("id") or "")
    text = str(msg.get("text") or "").strip()
    update_id = update.get("update_id")

    if not chat_id or not text:
        return {"handled": False, "reason": "EMPTY"}
    if allowed and chat_id != allowed:
        return {"handled": False, "reason": "UNAUTHORIZED_CHAT"}
    if isinstance(chat_store, PersistentChatStore) and update_id is not None:
        fresh = await chat_store.claim_telegram_update(pool, int(update_id))
        if not fresh:
            return {"handled": False, "reason": "DUPLICATE_UPDATE"}

    owns_http = http_client is None
    http = http_client or httpx.AsyncClient(timeout=20.0)
    try:
        cmd = text.split(" ", 1)[0].lower()
        if cmd in ("/start", "/help"):
            reply = (
                "NEXUS ready.\n"
                "/new — start fresh chat\n"
                "/brief — latest Daily Brief\n"
                "/status — system health\n"
                "Or send any AI/tech question."
            )
            if token:
                await _tg_call(http, token, "sendMessage", {"chat_id": chat_id, "text": reply})
            return {"handled": True, "reply": reply}

        if cmd == "/new":
            if isinstance(chat_store, PersistentChatStore):
                await chat_store.create_session(
                    pool,
                    tenant_id,
                    title="Telegram Research",
                    channel="telegram",
                    external_chat_id=chat_id,
                )
                reply = "Started a new saved Telegram chat session."
            else:
                chat_store.clear_tenant(str(tenant_id))
                reply = "Started a fresh chat session (memory cleared)."
            if token:
                await _tg_call(http, token, "sendMessage", {"chat_id": chat_id, "text": reply})
            return {"handled": True, "reply": reply}

        if cmd == "/status":
            async with pool.connection() as conn:
                cur = await conn.execute(
                    "SELECT COUNT(*) FILTER (WHERE circuit_state='CLOSED' AND NOT is_disabled), "
                    "pg_database_size(current_database()) FROM provider_buckets"
                )
                ready, db_bytes = await cur.fetchone()
            reply = f"Models ready: {int(ready)} | DB: {int(db_bytes) / (1024 * 1024):.1f} MB"
            if token:
                await _tg_call(http, token, "sendMessage", {"chat_id": chat_id, "text": reply})
            return {"handled": True, "reply": reply}

        if cmd == "/brief":
            async with pool.connection() as conn:
                cur = await conn.execute(
                    "SELECT content_json->>'report_markdown' FROM artifacts "
                    "WHERE artifact_type='DAILY_BRIEFING_REPORT' ORDER BY created_at DESC LIMIT 1"
                )
                row = await cur.fetchone()
            reply = str(row[0]) if row and row[0] else "No Daily Brief yet."
            if token:
                await _send_markdown(http, token, chat_id, reply)
            return {"handled": True, "reply": reply}

        # Autonomous research with live event-driven editMessageText progress.
        progress_msg_id: int | None = None
        if token:
            sent = await _tg_call(
                http, token, "sendMessage", {"chat_id": chat_id, "text": "Planning research..."}
            )
            progress_msg_id = (sent.get("result") or {}).get("message_id")

        monitor = ExecutionMonitor()
        sub_q = monitor.subscribe()
        lines: list[str] = []
        last_edit = 0.0

        async def _progress_consumer() -> None:
            nonlocal last_edit
            while True:
                evt = await sub_q.get()
                if evt is None:
                    break
                if evt.event_type in ("stage", "subagent"):
                    mark = "✓" if evt.status == "done" else ("✗" if evt.status == "failed" else "…")
                    line = f"{mark} {evt.label}" + (f" ({evt.detail})" if evt.detail else "")
                    lines.append(line)
                    now = time.monotonic()
                    if (
                        token
                        and progress_msg_id
                        and (now - last_edit >= 0.8 or evt.status == "done")
                    ):
                        last_edit = now
                        await _tg_call(
                            http,
                            token,
                            "editMessageText",
                            {
                                "chat_id": chat_id,
                                "message_id": progress_msg_id,
                                "text": "\n".join(lines[-8:])[:3500],
                            },
                        )

        if isinstance(chat_store, PersistentChatStore):
            tg_sess = await chat_store.get_or_create_telegram_session(
                pool, tenant_id, chat_id, title=text[:56]
            )
            tg_sid = tg_sess["id"]
            if tg_sess.get("title") in ("New Chat", "Telegram Research"):
                await chat_store.update_session(pool, tenant_id, tg_sid, title=text[:56])
            await chat_store.append_message(
                pool, tenant_id, tg_sid, role="user", content_md=text, route_mode="auto"
            )
            ev_index = await chat_store.hydrate_evidence_index(pool, tenant_id, tg_sid)
        else:
            sess_key = f"tg-{chat_id}"
            sess = chat_store.get(str(tenant_id), sess_key)
            if sess is None:
                sess = chat_store.create(
                    str(tenant_id),
                    title=text[:48],
                    channel="telegram",
                    session_id=sess_key,
                )
            ev_index = sess.index
            tg_sid = None

        consumer = asyncio.create_task(_progress_consumer())
        agent = OrchestratorAgent(pool, gateway, tenant_id)
        outcome = await agent.run(text, ev_index, mode="auto", monitor=monitor)
        await consumer

        if isinstance(chat_store, PersistentChatStore) and tg_sid is not None:
            await chat_store.save_evidence_chunks(pool, tenant_id, tg_sid, ev_index)
            cit_dicts = [
                {
                    "index": c.index,
                    "title": c.title,
                    "url": c.url,
                    "domain": c.domain,
                    "source_kind": c.source_kind,
                    "quote": c.quote,
                    "trust_label": c.trust_label,
                    "coi_flag": c.coi_flag,
                    "read_mode": c.read_mode,
                }
                for c in outcome.citations
            ]
            await chat_store.append_message(
                pool,
                tenant_id,
                tg_sid,
                role="assistant",
                content_md=outcome.answer_markdown,
                route_mode=outcome.route,
                status="done",
                monitor_events=outcome.timeline,
                citations=cit_dicts,
                sources_used=cit_dicts,
                follow_ups=outcome.follow_ups,
                meta_json={
                    "platform_counts": outcome.platform_counts,
                    "agent_reach_hits": outcome.agent_reach_hits,
                    "agent_reach_channels_used": outcome.agent_reach_channels_used,
                },
            )

        if token:
            if progress_msg_id:
                await _tg_call(
                    http,
                    token,
                    "deleteMessage",
                    {"chat_id": chat_id, "message_id": progress_msg_id},
                )
            await _send_markdown(http, token, chat_id, outcome.answer_markdown)
        return {"handled": True, "reply": outcome.answer_markdown}
    finally:
        if owns_http:
            await http.aclose()
