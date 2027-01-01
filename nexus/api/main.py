"""FastAPI backend exposing Fast-Path lookup, Runs, Memory, Sources, Watchlists, and Ops."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any
from uuid import UUID

import httpx
from dotenv import load_dotenv
from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from nexus.api.auth import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SEC,
    AuthContext,
    create_csrf_state_token,
    create_session_cookie_value,
    is_github_oauth_configured,
    require_auth,
    require_cron_or_admin_auth,
    resolve_optional_auth,
    verify_signed_token,
)
from nexus.api.chat_store import PersistentChatStore
from nexus.api.telegram import handle_telegram_update
from nexus.config import load_models_config, load_settings
from nexus.control_plane.dag import TaskSpec, cancel_run, create_run, enqueue_dag
from nexus.db.session import create_async_pool, tenant_transaction
from nexus.evidence.memory import (
    diff_claims_between,
    query_claims_as_of,
    query_graph_neighbors,
)
from nexus.experiments.runner import run_and_persist_experiment
from nexus.gateway.adapters.base import ProviderAdapter
from nexus.gateway.adapters.gemini import GeminiRestAdapter
from nexus.gateway.adapters.openai_compat import OpenAICompatAdapter
from nexus.gateway.service import InferenceGateway
from nexus.intelligence.forecasting import (
    create_forecast,
    get_calibration_summary,
    resolve_forecast,
)
from nexus.intelligence.trends import compute_weekly_trends, detect_research_gaps
from nexus.ops.compact import run_compaction
from nexus.research.monitor import ExecutionMonitor
from nexus.research.swarm import OrchestratorAgent
from nexus.retrieval.embedder import get_default_embedder
from nexus.retrieval.hybrid import hybrid_search
from nexus.schemas.core import ForecastProposal

load_dotenv()


class FastQueryBody(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=8, ge=1, le=25)
    rerank: bool = True


class CreateRunBody(BaseModel):
    mode: str = "INVESTIGATE"
    query_text: str = Field(min_length=1, max_length=2000)
    priority: int = 10
    token_budget: int = 75000


class VideoCompareBody(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=10)
    query_text: str = "Multi-video comparison"


class WatchlistCreate(BaseModel):
    source_kind: str
    identifier: str
    label: str
    cadence_hours: int = 24


class WatchlistPatch(BaseModel):
    is_enabled: bool | None = None
    cadence_hours: int | None = None
    label: str | None = None


class CreateForecastBody(BaseModel):
    question_text: str = Field(min_length=10, max_length=1000)
    p_forecast: float
    resolution_date: date


class ResolveForecastBody(BaseModel):
    outcome: int = Field(ge=0, le=1)


class RunExperimentBody(BaseModel):
    template_name: str
    seed: int = 42
    params: dict[str, Any] = Field(default_factory=dict)


class CompactBody(BaseModel):
    aggressive: bool = False


class CreateChatBody(BaseModel):
    title: str = "New Chat"
    channel: str = "web"


class ChatPatchBody(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    pinned: bool | None = None


class ChatMessageBody(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    mode: str = "auto"


def _build_api_gateway(pool: Any) -> InferenceGateway | None:
    cfg = load_models_config()
    base_urls = {k: p.base_url for k, p in cfg.providers.items()}
    api_key_envs = {k: p.api_key_env for k, p in cfg.providers.items()}
    oai = OpenAICompatAdapter(base_urls=base_urls, api_key_envs=api_key_envs)
    gem = GeminiRestAdapter()
    adapters: dict[str, ProviderAdapter] = {}
    for key, pcfg in cfg.providers.items():
        if not pcfg.enabled:
            continue
        if pcfg.api_key_env and not os.getenv(pcfg.api_key_env, "").strip():
            continue
        adapters[key] = gem if pcfg.family == "gemini" else oai
    return InferenceGateway(pool, cfg, adapters) if adapters else None


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    if not hasattr(app.state, "pool") or app.state.pool is None:
        settings = load_settings()
        pool = create_async_pool(settings.database_url_pooled, min_size=1, max_size=8)
        await pool.open()
        app.state.pool = pool
        app.state.owns_pool = True
    try:
        yield
    finally:
        if getattr(app.state, "owns_pool", False) and app.state.pool is not None:
            await app.state.pool.close()


def create_app(pool: Any | None = None) -> FastAPI:
    """Create the NEXUS v4.0 FastAPI app (accepts injected pool for tests)."""
    app = FastAPI(title="NEXUS v4.0 API", version="0.4.0", lifespan=_lifespan)
    app.state.pool = pool
    app.state.owns_pool = False
    app.state.chat_store = PersistentChatStore()

    origins_raw = os.getenv("NEXUS_CORS_ORIGINS", "http://localhost:3000")
    allow_origins = [o.strip() for o in origins_raw.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(HTTPException)
    async def _http_err_handler(_req: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict) and "code" in exc.detail:
            return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": f"HTTP_{exc.status_code}",
                    "message": str(exc.detail),
                    "retry_after_sec": None,
                }
            },
        )

    def _pool() -> Any:
        return app.state.pool

    def _chats() -> PersistentChatStore:
        return app.state.chat_store

    # --- Persistent Postgres-Backed Chats & SSE Stream (RLS-scoped) ---
    @app.get("/api/v1/chats")
    async def list_chats(auth: AuthContext = Depends(require_auth)) -> dict[str, Any]:
        return {"chats": await _chats().list_sessions(_pool(), auth.tenant_id)}

    @app.post("/api/v1/chats", status_code=status.HTTP_201_CREATED)
    async def create_chat(
        body: CreateChatBody,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        return await _chats().create_session(
            _pool(), auth.tenant_id, title=body.title, channel=body.channel
        )

    @app.get("/api/v1/chats/{session_id}")
    async def get_chat(
        session_id: str,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        sess = await _chats().get_session_with_messages(_pool(), auth.tenant_id, session_id)
        if sess is None:
            raise HTTPException(status_code=404, detail="Chat session not found.")
        return sess

    @app.patch("/api/v1/chats/{session_id}")
    async def patch_chat(
        session_id: str,
        body: ChatPatchBody,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        updated = await _chats().update_session(
            _pool(),
            auth.tenant_id,
            session_id,
            title=body.title,
            pinned=body.pinned,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="Chat session not found.")
        return updated

    @app.delete("/api/v1/chats/{session_id}")
    async def delete_chat(
        session_id: str,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        return {"deleted": await _chats().delete_session(_pool(), auth.tenant_id, session_id)}

    @app.post("/api/v1/chats/{session_id}/messages/stream")
    async def stream_chat_message(
        session_id: str,
        body: ChatMessageBody,
        auth: AuthContext = Depends(require_auth),
    ) -> StreamingResponse:
        store = _chats()
        sess = await store.get_session_with_messages(_pool(), auth.tenant_id, session_id)
        if sess is None:
            created = await store.create_session(
                _pool(),
                auth.tenant_id,
                title=body.message.strip()[:56],
                session_id=session_id,
            )
            sess_id = created["id"]
            sess_title = created["title"]
            history: list[dict[str, str]] = []
        else:
            sess_id = sess["id"]
            sess_title = sess["title"]
            if sess_title == "New Chat":
                new_title = body.message.strip()[:56]
                await store.update_session(_pool(), auth.tenant_id, sess_id, title=new_title)
                sess_title = new_title
            history = [
                {"role": m["role"], "content": m["content_md"]}
                for m in sess["messages"][-4:]
            ]

        await store.append_message(
            _pool(),
            auth.tenant_id,
            sess_id,
            role="user",
            content_md=body.message,
            route_mode=body.mode,
        )
        ev_index = await store.hydrate_evidence_index(_pool(), auth.tenant_id, sess_id)

        monitor = ExecutionMonitor()
        sub_q = monitor.subscribe()
        gw = _build_api_gateway(_pool())
        agent = OrchestratorAgent(_pool(), gw, auth.tenant_id)

        async def _sse_gen():
            import asyncio

            run_task = asyncio.create_task(
                agent.run(
                    body.message,
                    ev_index,
                    mode=body.mode,
                    history=history,
                    monitor=monitor,
                )
            )
            try:
                while True:
                    evt = await sub_q.get()
                    if evt is None:
                        break
                    if evt.event_type == "done":
                        continue  # emit enriched done after DB persistence
                    yield f"event: {evt.event_type}\ndata: {json.dumps(evt.to_dict())}\n\n"
                outcome = await run_task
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
                await store.save_evidence_chunks(_pool(), auth.tenant_id, sess_id, ev_index)
                meta_payload = {
                    "platform_counts": outcome.platform_counts,
                    "agent_reach_hits": outcome.agent_reach_hits,
                    "agent_reach_channels_used": outcome.agent_reach_channels_used,
                    "chunks_indexed": outcome.chunks_indexed,
                    "elapsed_ms": monitor.elapsed_ms(),
                }
                msg_id = await store.append_message(
                    _pool(),
                    auth.tenant_id,
                    sess_id,
                    role="assistant",
                    content_md=outcome.answer_markdown,
                    route_mode=outcome.route,
                    status="done",
                    monitor_events=outcome.timeline,
                    citations=cit_dicts,
                    sources_used=cit_dicts,
                    follow_ups=outcome.follow_ups,
                    meta_json=meta_payload,
                )
                done_evt = {
                    "event_type": "done",
                    "stage": "done",
                    "agent": "Monitor",
                    "status": "done",
                    "label": "Complete",
                    "elapsed_ms": monitor.elapsed_ms(),
                    "meta": {
                        "session_id": sess_id,
                        "session_title": sess_title,
                        "message_id": msg_id,
                    },
                }
                yield f"event: done\ndata: {json.dumps(done_evt)}\n\n"
            except Exception as exc:
                err_evt = {
                    "event_type": "error",
                    "stage": "error",
                    "agent": "Monitor",
                    "status": "failed",
                    "label": "Research stopped",
                    "detail": f"{type(exc).__name__}",
                    "elapsed_ms": monitor.elapsed_ms(),
                }
                yield f"event: error\ndata: {json.dumps(err_evt)}\n\n"
                done_evt = {
                    "event_type": "done",
                    "stage": "done",
                    "agent": "Monitor",
                    "status": "done",
                    "label": "Done",
                    "elapsed_ms": monitor.elapsed_ms(),
                    "meta": {"session_id": sess_id, "session_title": sess_title},
                }
                yield f"event: done\ndata: {json.dumps(done_evt)}\n\n"
            finally:
                monitor.unsubscribe(sub_q)

        return StreamingResponse(
            _sse_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    # --- Telegram Webhook (ready for future cloud deploy) ---
    @app.post("/api/v1/telegram/webhook")
    async def telegram_webhook(
        request: Request,
        secret: str | None = Header(default=None, alias="X-Telegram-Bot-Api-Secret-Token"),
    ) -> dict[str, Any]:
        expected = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
        if expected and secret != expected:
            raise HTTPException(status_code=403, detail="Invalid Telegram webhook secret.")
        update = await request.json()
        tenant_id = UUID(
            os.getenv("NEXUS_DEFAULT_TENANT_ID", "00000000-0000-0000-0000-000000000001")
        )
        return await handle_telegram_update(
            update,
            pool=_pool(),
            gateway=_build_api_gateway(_pool()),
            tenant_id=tenant_id,
            chat_store=_chats(),
        )

    # --- Health ---
    @app.get("/api/v1/health")
    async def health() -> dict[str, Any]:
        async with _pool().connection() as conn:
            await conn.execute("SELECT 1")
        return {"status": "ok", "version": "0.4.0"}

    # --- GitHub OAuth (strict allow-list: krish10a) ---
    @app.get("/api/v1/auth/me")
    async def auth_me(
        request: Request,
        x_nexus_key: str | None = Header(default=None, alias="X-NEXUS-KEY"),
        authorization: str | None = Header(default=None, alias="Authorization"),
        nexus_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    ) -> dict[str, Any]:
        ctx = resolve_optional_auth(
            x_nexus_key,
            authorization,
            nexus_session,
            host=request.headers.get("host"),
        )
        return {
            "authenticated": ctx is not None,
            "login": ctx.login if ctx else None,
            "auth_mode": ctx.auth_mode if ctx else None,
            "oauth_configured": is_github_oauth_configured(),
        }

    @app.get("/api/v1/auth/github/login")
    async def github_login(request: Request) -> RedirectResponse:
        client_id = os.getenv("GITHUB_OAUTH_CLIENT_ID", "").strip()
        if not client_id:
            raise HTTPException(
                status_code=503,
                detail="GitHub OAuth is not configured (missing GITHUB_OAUTH_CLIENT_ID).",
            )
        state = create_csrf_state_token()
        redirect_uri = str(request.base_url).rstrip("/") + "/api/v1/auth/github/callback"
        url = (
            f"https://github.com/login/oauth/authorize"
            f"?client_id={client_id}&scope=read:user&state={state}"
            f"&redirect_uri={redirect_uri}"
        )
        resp = RedirectResponse(url=url, status_code=302)
        is_https = request.url.scheme == "https" or (
            request.headers.get("x-forwarded-proto") == "https"
        )
        resp.set_cookie(
            key=CSRF_COOKIE_NAME,
            value=state,
            httponly=True,
            samesite="lax",
            secure=is_https,
            max_age=600,
        )
        return resp

    @app.get("/api/v1/auth/github/callback")
    async def github_callback(
        request: Request,
        code: str = Query(...),
        state: str = Query(...),
        csrf_cookie: str | None = Cookie(default=None, alias=CSRF_COOKIE_NAME),
    ) -> RedirectResponse:
        if not csrf_cookie or csrf_cookie != state or verify_signed_token(state) is None:
            raise HTTPException(status_code=403, detail="Invalid OAuth CSRF state.")

        client_id = os.getenv("GITHUB_OAUTH_CLIENT_ID", "").strip()
        client_secret = os.getenv("GITHUB_OAUTH_CLIENT_SECRET", "").strip()
        if not client_id or not client_secret:
            raise HTTPException(status_code=503, detail="GitHub OAuth is not configured.")

        async with httpx.AsyncClient(timeout=15.0) as http:
            tok_resp = await http.post(
                "https://github.com/login/oauth/access_token",
                headers={"Accept": "application/json"},
                json={"client_id": client_id, "client_secret": client_secret, "code": code},
            )
            if tok_resp.status_code != 200:
                raise HTTPException(status_code=401, detail="GitHub token exchange failed.")
            access_token = str(tok_resp.json().get("access_token") or "")
            if not access_token:
                raise HTTPException(status_code=401, detail="GitHub did not return access_token.")

            user_resp = await http.get(
                "https://api.github.com/user",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/vnd.github+json",
                },
            )
            if user_resp.status_code != 200:
                raise HTTPException(status_code=401, detail="Failed to fetch GitHub user.")
            user_data = user_resp.json()

        login = str(user_data.get("login") or "")
        user_id = str(user_data.get("id") or "")
        allowed_login = os.getenv("ALLOWED_GITHUB_LOGIN", "krish10a").strip().lower()
        allowed_id = os.getenv("ALLOWED_GITHUB_ID", "").strip()

        if login.lower() != allowed_login:
            raise HTTPException(status_code=403, detail="GitHub account not authorized.")
        if allowed_id and user_id != allowed_id:
            raise HTTPException(status_code=403, detail="GitHub numeric ID not authorized.")

        tenant_id = UUID(
            os.getenv("NEXUS_DEFAULT_TENANT_ID", "00000000-0000-0000-0000-000000000001")
        )
        session_val = create_session_cookie_value(tenant_id, login)
        is_https = request.url.scheme == "https" or (
            request.headers.get("x-forwarded-proto") == "https"
        )
        resp = RedirectResponse(url="/", status_code=302)
        resp.delete_cookie(key=CSRF_COOKIE_NAME)
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=session_val,
            httponly=True,
            samesite="lax",
            secure=is_https,
            max_age=SESSION_TTL_SEC,
        )
        return resp

    @app.post("/api/v1/auth/logout")
    async def auth_logout() -> JSONResponse:
        resp = JSONResponse(content={"ok": True})
        resp.delete_cookie(key=SESSION_COOKIE_NAME)
        return resp

    # --- Cron Heartbeat (keeps GH Actions schedule alive) ---
    @app.get("/api/v1/ops/heartbeat")
    async def ops_heartbeat(
        _authorized: bool = Depends(require_cron_or_admin_auth),
    ) -> dict[str, Any]:
        dispatched = False
        gh_pat = os.getenv("GITHUB_PAT", "").strip()
        owner = os.getenv("GITHUB_REPO_OWNER", "krish10a").strip()
        repo = os.getenv("GITHUB_REPO_NAME", "NEXUS-research-agent").strip()
        if gh_pat and owner and repo:
            async with httpx.AsyncClient(timeout=10.0) as http:
                r = await http.post(
                    f"https://api.github.com/repos/{owner}/{repo}/actions/workflows/"
                    "pulse-observe.yml/dispatches",
                    headers={
                        "Authorization": f"Bearer {gh_pat}",
                        "Accept": "application/vnd.github+json",
                    },
                    json={"ref": "main"},
                )
                dispatched = r.status_code in (200, 201, 204)
        return {"ok": True, "dispatched_observe": dispatched}

    # --- Fast-Path KB Lookup ---
    @app.post("/api/v1/query/fast")
    async def query_fast(
        body: FastQueryBody,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        embedder = get_default_embedder()
        use_lexical = type(embedder).__name__ == "HashEmbedder"
        q_vec = None if use_lexical else embedder.embed([body.query])[0]
        hits = await hybrid_search(
            _pool(),
            auth.tenant_id,
            body.query,
            q_vec,
            top_k=body.top_k,
            rerank=(body.rerank and not use_lexical),
            lexical_only=use_lexical,
        )
        source_ids = list({h.source_id for h in hits})
        claims: list[dict[str, Any]] = []
        neighbors: dict[str, Any] = {"nodes": [], "edges": []}

        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            if source_ids:
                ccur = await conn.execute(
                    """
                    SELECT DISTINCT c.id, c.statement, c.epistemic_status,
                           c.indep_cluster_count, c.subject_entity_id
                    FROM claims c
                    JOIN claim_evidence ce ON ce.claim_id = c.id
                    WHERE ce.source_id = ANY(%s::uuid[])
                      AND c.superseded_at IS NULL
                    LIMIT 15
                    """,
                    (source_ids,),
                )
                for r in await ccur.fetchall():
                    claims.append(
                        {
                            "id": str(r[0]),
                            "statement": str(r[1]),
                            "epistemic_status": str(r[2]),
                            "indep_cluster_count": int(r[3]),
                            "subject_entity_id": str(r[4]) if r[4] else None,
                        }
                    )
            else:
                ccur = await conn.execute(
                    """
                    SELECT id, statement, epistemic_status, indep_cluster_count, subject_entity_id
                    FROM claims
                    WHERE superseded_at IS NULL
                    ORDER BY recorded_at DESC
                    LIMIT 10
                    """
                )
                for r in await ccur.fetchall():
                    claims.append(
                        {
                            "id": str(r[0]),
                            "statement": str(r[1]),
                            "epistemic_status": str(r[2]),
                            "indep_cluster_count": int(r[3]),
                            "subject_entity_id": str(r[4]) if r[4] else None,
                        }
                    )

        first_ent = next((c["subject_entity_id"] for c in claims if c["subject_entity_id"]), None)
        if first_ent:
            neighbors = await query_graph_neighbors(_pool(), auth.tenant_id, first_ent, max_depth=1)

        return {
            "query": body.query,
            "chunks": [
                {
                    "chunk_id": str(h.chunk_id),
                    "source_id": str(h.source_id),
                    "text_content": h.text_content,
                    "section_path": h.section_path,
                    "rrf_score": h.rrf_score,
                    "rerank_score": h.rerank_score,
                    "source_title": h.source_title,
                    "source_url": h.source_url,
                    "root_domain": h.root_domain,
                    "source_type": h.source_type,
                    "published_at": h.published_at,
                }
                for h in hits
            ],
            "claims": claims,
            "neighbors": neighbors,
        }

    # --- Runs ---
    @app.post("/api/v1/runs", status_code=status.HTTP_202_ACCEPTED)
    async def create_run_endpoint(
        body: CreateRunBody,
        auth: AuthContext = Depends(require_auth),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> dict[str, Any]:
        run_id = await create_run(
            _pool(),
            auth.tenant_id,
            body.mode,
            body.query_text,
            priority=body.priority,
            token_budget=body.token_budget,
            idempotency_key=idempotency_key,
        )
        await enqueue_dag(
            _pool(),
            auth.tenant_id,
            run_id,
            [TaskSpec("w1_plan", "W1_PLANNER", dag_depth=0, priority_lane="P0_INTERACTIVE")],
            [],
        )
        return {"run_id": str(run_id), "status": "RUNNING"}

    @app.get("/api/v1/runs")
    async def list_runs(auth: AuthContext = Depends(require_auth)) -> dict[str, Any]:
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cur = await conn.execute(
                """
                SELECT id, mode, query_text, status, tokens_spent, token_budget,
                       replan_count, created_at, completed_at
                FROM research_runs
                ORDER BY created_at DESC
                LIMIT 50
                """
            )
            items = [
                {
                    "id": str(r[0]),
                    "mode": str(r[1]),
                    "query_text": str(r[2]),
                    "status": str(r[3]),
                    "tokens_spent": int(r[4]),
                    "token_budget": int(r[5]),
                    "replan_count": int(r[6]),
                    "created_at": r[7].isoformat() if r[7] else None,
                    "completed_at": r[8].isoformat() if r[8] else None,
                }
                for r in await cur.fetchall()
            ]
        return {"runs": items}

    @app.get("/api/v1/runs/{run_id}")
    async def get_run(run_id: UUID, auth: AuthContext = Depends(require_auth)) -> dict[str, Any]:
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            rcur = await conn.execute(
                """
                SELECT id, mode, query_text, status, tokens_spent, token_budget,
                       replan_count, cancel_requested, created_at, completed_at
                FROM research_runs WHERE id = %s
                """,
                (run_id,),
            )
            r = await rcur.fetchone()
            if r is None:
                raise HTTPException(status_code=404, detail="Run not found.")

            tcur = await conn.execute(
                """
                SELECT id, task_key, task_class, dag_depth, status,
                       attempt_count, wait_reason, error_detail
                FROM dag_tasks WHERE run_id = %s
                ORDER BY dag_depth ASC, created_at ASC
                """,
                (run_id,),
            )
            tasks = [
                {
                    "id": str(t[0]),
                    "task_key": str(t[1]),
                    "task_class": str(t[2]),
                    "dag_depth": int(t[3]),
                    "status": str(t[4]),
                    "attempt_count": int(t[5]),
                    "wait_reason": str(t[6]) if t[6] else None,
                    "error_detail": str(t[7]) if t[7] else None,
                }
                for t in await tcur.fetchall()
            ]

            acur = await conn.execute(
                "SELECT id, artifact_type, content_json, created_at "
                "FROM artifacts WHERE run_id = %s",
                (run_id,),
            )
            artifacts = []
            report_markdown = None
            coverage_report = None
            for a in await acur.fetchall():
                cjson = dict(a[2] or {})
                if a[1] in (
                    "DAILY_BRIEFING_REPORT",
                    "INVESTIGATION_REPORT",
                    "VIDEO_COMPARISON_REPORT",
                ):
                    report_markdown = cjson.get("report_markdown")
                    coverage_report = cjson.get("coverage_report")
                artifacts.append(
                    {
                        "id": str(a[0]),
                        "artifact_type": str(a[1]),
                        "content_json": cjson,
                        "created_at": a[3].isoformat() if a[3] else None,
                    }
                )

        return {
            "run": {
                "id": str(r[0]),
                "mode": str(r[1]),
                "query_text": str(r[2]),
                "status": str(r[3]),
                "tokens_spent": int(r[4]),
                "token_budget": int(r[5]),
                "replan_count": int(r[6]),
                "cancel_requested": bool(r[7]),
                "created_at": r[8].isoformat() if r[8] else None,
                "completed_at": r[9].isoformat() if r[9] else None,
            },
            "tasks": tasks,
            "artifacts": artifacts,
            "report_markdown": report_markdown,
            "coverage_report": coverage_report,
        }

    @app.get("/api/v1/runs/{run_id}/events")
    async def get_run_events(
        run_id: UUID,
        after_seq: int = Query(default=0, ge=0),
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cur = await conn.execute(
                """
                SELECT seq, event_type, task_id, payload, created_at
                FROM execution_events
                WHERE run_id = %s AND seq > %s
                ORDER BY seq ASC
                LIMIT 100
                """,
                (run_id, after_seq),
            )
            events = [
                {
                    "seq": int(e[0]),
                    "event_type": str(e[1]),
                    "task_id": str(e[2]) if e[2] else None,
                    "payload": dict(e[3] or {}),
                    "created_at": e[4].isoformat() if e[4] else None,
                }
                for e in await cur.fetchall()
            ]
        return {"events": events}

    @app.post("/api/v1/runs/{run_id}/cancel")
    async def cancel_run_endpoint(
        run_id: UUID,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        cancelled = await cancel_run(_pool(), auth.tenant_id, run_id)
        return {"run_id": str(run_id), "cancelled_tasks": cancelled}

    # --- Videos Compare ---
    @app.post("/api/v1/videos/compare", status_code=status.HTTP_202_ACCEPTED)
    async def compare_videos(
        body: VideoCompareBody,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        run_id = await create_run(
            _pool(), auth.tenant_id, "VIDEO_COMPARE", body.query_text, priority=20
        )
        tasks = [
            TaskSpec(
                f"video_{i}",
                "ANALYZE_VIDEO_MULTIMODAL",
                dag_depth=0,
                payload={"url": u},
            )
            for i, u in enumerate(body.urls)
        ]
        await enqueue_dag(_pool(), auth.tenant_id, run_id, tasks, [])
        return {"run_id": str(run_id), "status": "RUNNING", "video_count": len(body.urls)}

    # --- Briefings ---
    @app.get("/api/v1/briefings/latest")
    async def briefings_latest(auth: AuthContext = Depends(require_auth)) -> JSONResponse:
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            bcur = await conn.execute(
                """
                SELECT a.run_id, a.content_json, a.created_at
                FROM artifacts a
                WHERE a.artifact_type IN ('DAILY_BRIEFING_REPORT', 'INVESTIGATION_REPORT')
                ORDER BY a.created_at DESC
                LIMIT 1
                """
            )
            brow = await bcur.fetchone()

            dcur = await conn.execute(
                """
                SELECT id, statement, epistemic_status, contradiction_count, recorded_at
                FROM claims
                WHERE epistemic_status = 'DISPUTED'
                ORDER BY recorded_at DESC
                LIMIT 10
                """
            )
            disputed = [
                {
                    "id": str(r[0]),
                    "statement": str(r[1]),
                    "epistemic_status": str(r[2]),
                    "contradiction_count": int(r[3]),
                    "recorded_at": r[4].isoformat() if r[4] else None,
                }
                for r in await dcur.fetchall()
            ]

            qcur = await conn.execute(
                """
                SELECT id, question_text, status, priority_score, linked_claim_id
                FROM open_questions
                WHERE status IN ('OPEN', 'INVESTIGATING')
                ORDER BY priority_score DESC, created_at DESC
                LIMIT 15
                """
            )
            questions = [
                {
                    "id": str(r[0]),
                    "question_text": str(r[1]),
                    "status": str(r[2]),
                    "priority_score": float(r[3]),
                    "linked_claim_id": str(r[4]) if r[4] else None,
                }
                for r in await qcur.fetchall()
            ]

        return JSONResponse(
            content={
                "briefing": (
                    {
                        "run_id": str(brow[0]) if brow[0] else None,
                        "content": dict(brow[1] or {}),
                        "created_at": brow[2].isoformat() if brow[2] else None,
                    }
                    if brow is not None
                    else None
                ),
                "disputed_claims": disputed,
                "open_questions": questions,
            },
            headers={"Cache-Control": "no-store"},
        )

    # --- Claims & Diff ---
    @app.get("/api/v1/claims")
    async def list_claims(
        status_filter: str | None = Query(default=None, alias="status"),
        entity_id: UUID | None = Query(default=None),
        as_of: str | None = Query(default=None),
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        if as_of:
            as_of_ts = datetime.fromisoformat(as_of.replace("Z", "+00:00").replace(" ", "+"))
            items = await query_claims_as_of(
                _pool(),
                auth.tenant_id,
                as_of_ts,
                subject_entity_id=entity_id,
                epistemic_status=status_filter,
            )
            return {"claims": items}

        clauses = ["TRUE"]
        params: list[Any] = []
        if status_filter:
            clauses.append("epistemic_status = %s")
            params.append(status_filter)
        if entity_id:
            clauses.append("subject_entity_id = %s")
            params.append(entity_id)

        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cur = await conn.execute(
                f"""
                SELECT id, statement, subject_entity_id, predicate, epistemic_status,
                       extracted_by_family, audited_by_family, indep_cluster_count,
                       contradiction_count, coi_flag, recorded_at, superseded_at
                FROM claims
                WHERE {' AND '.join(clauses)}
                ORDER BY recorded_at DESC
                LIMIT 100
                """,
                tuple(params),
            )
            items = [
                {
                    "id": str(r[0]),
                    "statement": str(r[1]),
                    "subject_entity_id": str(r[2]) if r[2] else None,
                    "predicate": str(r[3]),
                    "epistemic_status": str(r[4]),
                    "extracted_by_family": str(r[5]),
                    "audited_by_family": str(r[6]) if r[6] else None,
                    "indep_cluster_count": int(r[7]),
                    "contradiction_count": int(r[8]),
                    "coi_flag": bool(r[9]),
                    "recorded_at": r[10].isoformat() if r[10] else None,
                    "superseded_at": r[11].isoformat() if r[11] else None,
                }
                for r in await cur.fetchall()
            ]
        return {"claims": items}

    @app.get("/api/v1/claims/diff")
    async def claims_diff(
        since: str = Query(...),
        until: str = Query(...),
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        since_ts = datetime.fromisoformat(since.replace("Z", "+00:00").replace(" ", "+"))
        until_ts = datetime.fromisoformat(until.replace("Z", "+00:00").replace(" ", "+"))
        return await diff_claims_between(_pool(), auth.tenant_id, since_ts, until_ts)

    # --- Graph ---
    @app.get("/api/v1/graph/neighbors")
    async def graph_neighbors(
        entity_id: UUID = Query(...),
        depth: int = Query(default=2, ge=1, le=4),
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        return await query_graph_neighbors(_pool(), auth.tenant_id, entity_id, max_depth=depth)

    # --- Sources ---
    @app.get("/api/v1/sources")
    async def list_sources(
        source_type: str | None = Query(default=None),
        cluster_id: UUID | None = Query(default=None),
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        clauses = ["TRUE"]
        params: list[Any] = []
        if source_type:
            clauses.append("s.source_kind = %s")
            params.append(source_type)
        if cluster_id:
            clauses.append("s.corroboration_cluster_id = %s")
            params.append(cluster_id)

        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cur = await conn.execute(
                f"""
                SELECT s.id, s.source_kind, s.canonical_url, s.title, s.root_domain,
                       s.corroboration_cluster_id, s.is_canonical_rep, s.authority_tier,
                       s.injection_suspected, s.ingested_at,
                       (SELECT coverage_mode FROM media_processing_audit m
                        WHERE m.source_id = s.id ORDER BY processed_at DESC LIMIT 1) AS cov_mode,
                       (SELECT COUNT(*) FROM sources s2
                        WHERE s2.corroboration_cluster_id = s.corroboration_cluster_id) AS cl_cnt
                FROM sources s
                WHERE {' AND '.join(clauses)}
                ORDER BY s.ingested_at DESC
                LIMIT 100
                """,
                tuple(params),
            )
            items = [
                {
                    "id": str(r[0]),
                    "source_kind": str(r[1]),
                    "canonical_url": str(r[2]),
                    "title": str(r[3]),
                    "root_domain": str(r[4]) if r[4] else None,
                    "corroboration_cluster_id": str(r[5]) if r[5] else None,
                    "is_canonical_rep": bool(r[6]),
                    "authority_tier": int(r[7]),
                    "injection_suspected": bool(r[8]),
                    "ingested_at": r[9].isoformat() if r[9] else None,
                    "coverage_mode": str(r[10]) if r[10] else None,
                    "cluster_member_count": int(r[11] or 1),
                }
                for r in await cur.fetchall()
            ]
        return {"sources": items}

    # --- Watchlists ---
    @app.get("/api/v1/watchlists")
    async def list_watchlists(auth: AuthContext = Depends(require_auth)) -> dict[str, Any]:
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cur = await conn.execute(
                """
                SELECT id, source_kind, identifier, label, cadence_hours, is_enabled, last_polled_at
                FROM watchlists ORDER BY created_at DESC
                """
            )
            items = [
                {
                    "id": str(r[0]),
                    "source_kind": str(r[1]),
                    "identifier": str(r[2]),
                    "label": str(r[3]),
                    "cadence_hours": int(r[4]),
                    "is_enabled": bool(r[5]),
                    "last_polled_at": r[6].isoformat() if r[6] else None,
                }
                for r in await cur.fetchall()
            ]
        return {"watchlists": items}

    @app.post("/api/v1/watchlists", status_code=status.HTTP_201_CREATED)
    async def create_watchlist(
        body: WatchlistCreate,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cur = await conn.execute(
                """
                INSERT INTO watchlists (tenant_id, source_kind, identifier, label, cadence_hours)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id
                """,
                (auth.tenant_id, body.source_kind, body.identifier, body.label, body.cadence_hours),
            )
            wid = (await cur.fetchone())[0]
        return {"id": str(wid)}

    @app.patch("/api/v1/watchlists/{watchlist_id}")
    async def patch_watchlist(
        watchlist_id: UUID,
        body: WatchlistPatch,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        updates: list[str] = []
        params: list[Any] = []
        if body.is_enabled is not None:
            updates.append("is_enabled = %s")
            params.append(body.is_enabled)
        if body.cadence_hours is not None:
            updates.append("cadence_hours = %s")
            params.append(body.cadence_hours)
        if body.label is not None:
            updates.append("label = %s")
            params.append(body.label)
        if not updates:
            return {"updated": False}
        params.append(watchlist_id)
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cur = await conn.execute(
                f"UPDATE watchlists SET {', '.join(updates)} WHERE id = %s",
                tuple(params),
            )
            return {"updated": (cur.rowcount or 0) > 0}

    @app.delete("/api/v1/watchlists/{watchlist_id}")
    async def delete_watchlist(
        watchlist_id: UUID,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cur = await conn.execute(
                "DELETE FROM watchlists WHERE id = %s",
                (watchlist_id,),
            )
            return {"deleted": (cur.rowcount or 0) > 0}

    # --- Ops Cockpit ---
    @app.get("/api/v1/ops/health")
    async def ops_health(auth: AuthContext = Depends(require_auth)) -> dict[str, Any]:
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cfg = load_models_config()
            active_keys = [
                k for k, p in cfg.providers.items() if p.enabled and k != "local:ollama"
            ]
            if os.getenv("OLLAMA_BASE_URL", "").strip() and "local:ollama" in cfg.providers:
                active_keys.append("local:ollama")
            pcur = await conn.execute(
                """
                SELECT provider_key, model_family, rpm_limit, rpm_tokens_avail,
                       tpm_limit, tpm_tokens_avail, rpd_limit, rpd_used,
                       media_sec_limit, media_sec_used, inflight_count, max_concurrency,
                       circuit_state, is_disabled, cooldown_until
                FROM provider_buckets
                WHERE provider_key = ANY(%s::text[])
                ORDER BY provider_key ASC
                """,
                (active_keys,),
            )
            providers = [
                {
                    "provider_key": str(p[0]),
                    "model_family": str(p[1]),
                    "rpm_limit": int(p[2]),
                    "rpm_tokens_avail": float(p[3]),
                    "tpm_limit": int(p[4]),
                    "tpm_tokens_avail": float(p[5]),
                    "rpd_limit": int(p[6]),
                    "rpd_used": int(p[7]),
                    "media_sec_limit": int(p[8]),
                    "media_sec_used": int(p[9]),
                    "inflight_count": int(p[10]),
                    "max_concurrency": int(p[11]),
                    "circuit_state": str(p[12]),
                    "is_disabled": bool(p[13]),
                    "cooldown_until": p[14].isoformat() if p[14] else None,
                }
                for p in await pcur.fetchall()
            ]
            ready_count = sum(
                1 for p in providers if p["circuit_state"] == "CLOSED" and not p["is_disabled"]
            )

            qcur = await conn.execute(
                "SELECT status, COUNT(*) FROM dag_tasks GROUP BY status"
            )
            queue_by_status = {str(r[0]): int(r[1]) for r in await qcur.fetchall()}

            dcur = await conn.execute(
                """
                SELECT id, run_id, task_key, task_class, attempt_count, error_detail
                FROM dag_tasks
                WHERE status = 'DEAD_LETTER'
                ORDER BY updated_at DESC
                LIMIT 25
                """
            )
            dead_letters = [
                {
                    "id": str(r[0]),
                    "run_id": str(r[1]),
                    "task_key": str(r[2]),
                    "task_class": str(r[3]),
                    "attempt_count": int(r[4]),
                    "error_detail": str(r[5]) if r[5] else None,
                }
                for r in await dcur.fetchall()
            ]

            sz_cur = await conn.execute("SELECT pg_database_size(current_database())")
            db_bytes = int((await sz_cur.fetchone())[0])
            db_mb = round(db_bytes / (1024 * 1024), 2)

            ev_cur = await conn.execute(
                "SELECT COUNT(*), COUNT(*) FILTER (WHERE quote_verified = FALSE) "
                "FROM claim_evidence"
            )
            ev_total, ev_rejected = await ev_cur.fetchone()
            rejected_rate = (float(ev_rejected) / float(ev_total)) if ev_total else 0.0

        return {
            "providers": providers,
            "ready_count": ready_count,
            "total_configured": len(providers),
            "queue_by_status": queue_by_status,
            "dead_letter_tasks": dead_letters,
            "db_size_mb": db_mb,
            "db_cap_mb": 1000.0,
            "rejected_quote_rate": round(rejected_rate, 4),
        }

    @app.post("/api/v1/ops/dlq/{task_id}/replay")
    async def replay_dlq_task(
        task_id: UUID,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cur = await conn.execute(
                """
                UPDATE dag_tasks
                SET status = 'PENDING',
                    attempt_count = 0,
                    not_before = clock_timestamp(),
                    error_detail = NULL,
                    wait_reason = NULL,
                    updated_at = clock_timestamp()
                WHERE id = %s AND status = 'DEAD_LETTER'
                RETURNING id, run_id
                """,
                (task_id,),
            )
            row = await cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Dead-letter task not found.")
            await conn.execute(
                """
                INSERT INTO execution_events (tenant_id, run_id, task_id, event_type, payload)
                VALUES (%s, %s, %s, 'DLQ_REPLAYED', %s::jsonb)
                """,
                (auth.tenant_id, row[1], task_id, json.dumps({"replayed_by": auth.token_label})),
            )
        return {"task_id": str(task_id), "status": "PENDING"}

    # --- Trends ---
    @app.get("/api/v1/trends")
    async def get_trends(
        window_days: int = Query(default=30, ge=1, le=365),
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cur = await conn.execute(
                """
                SELECT id, topic_key, entity_id, window_start, window_end,
                       mention_count, velocity_score,
                       attention_score, research_score, dev_adoption_score, prod_adoption_score,
                       entropy_bits, hype_dominated, insufficient_baseline,
                       cusum_alert, cusum_stat, breakdown_json
                FROM trend_signals
                WHERE window_end >= clock_timestamp() - make_interval(days => %s)
                ORDER BY window_end DESC, mention_count DESC
                LIMIT 100
                """,
                (window_days,),
            )
            signals = [
                {
                    "id": str(r[0]),
                    "topic_key": str(r[1]),
                    "entity_id": str(r[2]) if r[2] else None,
                    "window_start": r[3].isoformat() if r[3] else None,
                    "window_end": r[4].isoformat() if r[4] else None,
                    "mention_count": int(r[5]),
                    "velocity_score": float(r[6]),
                    "attention_score": float(r[7]),
                    "research_score": float(r[8]),
                    "dev_adoption_score": float(r[9]),
                    "prod_adoption_score": float(r[10]),
                    "entropy_bits": float(r[11]),
                    "hype_dominated": bool(r[12]),
                    "insufficient_baseline": bool(r[13]),
                    "cusum_alert": bool(r[14]),
                    "cusum_stat": float(r[15]),
                    "breakdown_json": dict(r[16] or {}),
                }
                for r in await cur.fetchall()
            ]
        gaps = await detect_research_gaps(_pool(), auth.tenant_id)
        return {"signals": signals, "research_gaps": gaps, "window_days": window_days}

    @app.post("/api/v1/trends/recompute")
    async def recompute_trends(auth: AuthContext = Depends(require_auth)) -> dict[str, Any]:
        count = await compute_weekly_trends(_pool(), auth.tenant_id)
        return {"recomputed_signals": count}

    # --- Forecasts ---
    @app.get("/api/v1/forecasts")
    async def list_forecasts(auth: AuthContext = Depends(require_auth)) -> dict[str, Any]:
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cur = await conn.execute(
                """
                SELECT id, question_text, p_forecast, resolution_date,
                       outcome, brier_score, resolved_at, created_at
                FROM forecasts
                ORDER BY created_at DESC
                LIMIT 100
                """
            )
            items = [
                {
                    "id": str(r[0]),
                    "question_text": str(r[1]),
                    "p_forecast": float(r[2]),
                    "resolution_date": r[3].isoformat() if r[3] else None,
                    "outcome": int(r[4]) if r[4] is not None else None,
                    "brier_score": float(r[5]) if r[5] is not None else None,
                    "resolved_at": r[6].isoformat() if r[6] else None,
                    "created_at": r[7].isoformat() if r[7] else None,
                }
                for r in await cur.fetchall()
            ]
        cal = await get_calibration_summary(_pool(), auth.tenant_id)
        return {"forecasts": items, "calibration_summary": cal}

    @app.post("/api/v1/forecasts", status_code=status.HTTP_201_CREATED)
    async def create_forecast_endpoint(
        body: CreateForecastBody,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            proposal = ForecastProposal(
                question_text=body.question_text,
                p_forecast=body.p_forecast,
                resolution_date=body.resolution_date,
            )
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        fid = await create_forecast(_pool(), auth.tenant_id, proposal)
        return {"id": str(fid)}

    @app.post("/api/v1/forecasts/{forecast_id}/resolve")
    async def resolve_forecast_endpoint(
        forecast_id: UUID,
        body: ResolveForecastBody,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            return await resolve_forecast(_pool(), auth.tenant_id, forecast_id, body.outcome)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # --- Experiments ---
    @app.get("/api/v1/experiments")
    async def list_experiments(auth: AuthContext = Depends(require_auth)) -> dict[str, Any]:
        async with tenant_transaction(_pool(), auth.tenant_id) as conn:
            cur = await conn.execute(
                """
                SELECT id, name, template_name, status, code_sha256, dataset_sha256,
                       seed, backend, metrics_json, chart_spec, error_detail, created_at
                FROM experiments
                ORDER BY created_at DESC
                LIMIT 50
                """
            )
            items = [
                {
                    "id": str(r[0]),
                    "name": str(r[1]),
                    "template_name": str(r[2]) if r[2] else None,
                    "status": str(r[3]),
                    "code_sha256": str(r[4]) if r[4] else None,
                    "dataset_sha256": str(r[5]) if r[5] else None,
                    "seed": int(r[6]),
                    "backend": str(r[7]),
                    "metrics_json": dict(r[8] or {}),
                    "chart_spec": dict(r[9]) if r[9] else None,
                    "error_detail": str(r[10]) if r[10] else None,
                    "created_at": r[11].isoformat() if r[11] else None,
                }
                for r in await cur.fetchall()
            ]
        return {"experiments": items}

    @app.post("/api/v1/experiments/run", status_code=status.HTTP_201_CREATED)
    async def run_experiment_endpoint(
        body: RunExperimentBody,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        try:
            return await run_and_persist_experiment(
                _pool(),
                auth.tenant_id,
                body.template_name,
                seed=body.seed,
                params=body.params,
                backend="subprocess",
            )
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # --- Ops Compact ---
    @app.post("/api/v1/ops/compact")
    async def ops_compact_endpoint(
        body: CompactBody,
        auth: AuthContext = Depends(require_auth),
    ) -> dict[str, Any]:
        _ = auth
        return await run_compaction(_pool(), aggressive=body.aggressive)

    return app


app = create_app()
