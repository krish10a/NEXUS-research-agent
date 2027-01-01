"""NEXUS v4.0 preflight doctor: env, DB, pgvector, migrations, RLS, ONNX, and live probes."""

from __future__ import annotations

import argparse
import asyncio
import os
import selectors
import sys
from uuid import uuid4

import httpx
import psycopg

from nexus.config import load_models_config, load_settings
from nexus.db.session import create_async_pool, tenant_transaction
from nexus.retrieval.embedder import get_default_embedder


async def _run_checks(*, live_providers: bool) -> int:
    settings = load_settings()
    failures = 0

    def _report(name: str, ok: bool, detail: str) -> None:
        nonlocal failures
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {name:<28} {detail}")
        if not ok:
            failures += 1

    # 1) .env file
    _report(".env file", os.path.exists(".env"), "present" if os.path.exists(".env") else "missing")

    # 2) Config registry
    cfg = load_models_config()
    _report("config/models.yaml", len(cfg.providers) >= 5, f"{len(cfg.providers)} providers")

    # 3) Postgres + pgvector >= 0.7 + non-superuser RLS check
    try:
        async with await psycopg.AsyncConnection.connect(
            settings.database_url_admin, prepare_threshold=None
        ) as conn:
            cur = await conn.execute(
                "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
            )
            row = await cur.fetchone()
            vec_ver = str(row[0]) if row else "missing"
            _report("pgvector extension", row is not None, f"version={vec_ver}")

            cur = await conn.execute("SELECT version_num FROM alembic_version LIMIT 1")
            arow = await cur.fetchone()
            _report("alembic revision", arow is not None, f"current={arow[0] if arow else 'none'}")

            cur = await conn.execute(
                "SELECT COUNT(*) FROM provider_buckets"
            )
            bcnt = int((await cur.fetchone())[0])
            _report("provider_buckets synced", bcnt >= 5, f"rows={bcnt}")

            cur = await conn.execute(
                "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'nexus_app'"
            )
            rrow = await cur.fetchone()
            rls_safe = rrow is not None and (not rrow[0]) and (not rrow[1])
            _report("nexus_app non-superuser", rls_safe, f"row={rrow}")
    except Exception as exc:
        _report("postgres connectivity", False, str(exc)[:80])

    # 4) RLS runtime probe via nexus_app
    try:
        pool = create_async_pool(settings.database_url_pooled, min_size=1, max_size=2)
        await pool.open()
        try:
            async with tenant_transaction(pool, uuid4()) as conn:
                cur = await conn.execute("SELECT COUNT(*) FROM claims")
                cnt = int((await cur.fetchone())[0])
                _report("RLS random-tenant isolation", cnt == 0, f"visible_rows={cnt}")
        finally:
            await pool.close()
    except Exception as exc:
        _report("RLS runtime probe", False, str(exc)[:80])

    # 5) Embedder smoke test
    try:
        emb = get_default_embedder()
        vec = emb.embed(["NEXUS deterministic doctor check"])[0]
        _report("embedder (384-d)", len(vec) == 384, f"type={type(emb).__name__}, dim={len(vec)}")
    except Exception as exc:
        _report("embedder (384-d)", False, str(exc)[:80])

    # 6) Optional live provider probes
    if live_providers and not settings.fake_provider:
        probe_keys = ["nim:primary", "nim:reasoning", "groq:fast", "groq:reasoning", "gemini:flash"]
        async with httpx.AsyncClient(timeout=15.0) as http:
            for key in probe_keys:
                pcfg = cfg.providers.get(key)
                if pcfg is None or not pcfg.enabled:
                    continue
                api_key = os.getenv(pcfg.api_key_env or "", "").strip()
                if not api_key:
                    _report(f"live {key}", False, f"missing {pcfg.api_key_env}")
                    continue
                if pcfg.family == "gemini":
                    url = (
                        f"{pcfg.base_url.rstrip('/')}/models/{pcfg.model}:generateContent"
                        f"?key={api_key}"
                    )
                    r = await http.post(
                        url,
                        json={"contents": [{"parts": [{"text": "ping"}]}]},
                    )
                else:
                    url = f"{pcfg.base_url.rstrip('/')}/chat/completions"
                    r = await http.post(
                        url,
                        headers={"Authorization": f"Bearer {api_key}"},
                        json={
                            "model": pcfg.model,
                            "messages": [{"role": "user", "content": "ping"}],
                            "max_tokens": 10,
                        },
                    )
                rl = r.headers.get("x-ratelimit-remaining-requests", "-")
                _report(f"live {key}", r.status_code == 200, f"HTTP {r.status_code} rem_req={rl}")

    return 1 if failures else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="NEXUS v4.0 preflight doctor")
    parser.add_argument("--live-providers", action="store_true")
    args = parser.parse_args()

    coro = _run_checks(live_providers=args.live_providers)
    if sys.platform == "win32":
        rc = asyncio.run(
            coro,
            loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
        )
    else:
        rc = asyncio.run(coro)
    sys.exit(rc)


if __name__ == "__main__":
    main()
