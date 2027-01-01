"""Real Observe -> Briefing runner for localhost & GitHub Actions.

Polls ALL watchlist types (ARXIV, RSS, GITHUB, YOUTUBE), deduplicates by normalized
title + base arXiv ID, strips all HTML tags, extracts + audits claims, and generates
a real AI-synthesized Daily Brief.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import selectors
import sys
from uuid import UUID

from dotenv import load_dotenv

from nexus.config import ModelsConfig, load_models_config, load_settings
from nexus.db.session import create_async_pool, tenant_transaction
from nexus.gateway.adapters.base import ProviderAdapter
from nexus.gateway.adapters.fake import FakeProviderAdapter
from nexus.gateway.adapters.gemini import GeminiRestAdapter
from nexus.gateway.adapters.openai_compat import OpenAICompatAdapter
from nexus.gateway.quota import sync_provider_buckets
from nexus.gateway.service import InferenceGateway
from nexus.ingest.connectors.arxiv import fetch_arxiv_category
from nexus.ingest.connectors.base import ConnectorItem
from nexus.ingest.connectors.github import fetch_github_releases
from nexus.ingest.connectors.rss import fetch_rss_feed, strip_html
from nexus.ingest.dedup import canonicalize_url
from nexus.multimodal.youtube import fetch_channel_rss
from nexus.workers.auditor import run_w4_auditor
from nexus.workers.observe_pipeline import run_daily_briefing_pipeline

load_dotenv()

_ARXIV_BASE_RE = re.compile(r"([0-9]{4}\.[0-9]{4,5})(?:v[0-9]+)?", re.IGNORECASE)


def _dedup_items(items: list[ConnectorItem]) -> list[ConnectorItem]:
    seen_titles: set[str] = set()
    seen_arxiv: set[str] = set()
    out: list[ConnectorItem] = []
    for it in items:
        clean_title = strip_html(it.title).strip()
        norm_title = " ".join(clean_title.lower().split())
        if norm_title in seen_titles:
            continue
        if it.source_kind == "ARXIV":
            m = _ARXIV_BASE_RE.search(it.url)
            if m:
                base_id = m.group(1)
                if base_id in seen_arxiv:
                    continue
                seen_arxiv.add(base_id)
        seen_titles.add(norm_title)
        out.append(
            ConnectorItem(
                source_kind=it.source_kind,
                external_id=it.external_id,
                url=canonicalize_url(it.url),
                title=clean_title,
                text=strip_html(it.text),
                authors=it.authors,
                published_at=it.published_at,
                origin_org=it.origin_org,
                authority_tier=it.authority_tier,
                etag=it.etag,
                last_modified=it.last_modified,
                metadata=it.metadata,
            )
        )
    return out


def _build_adapters(cfg: ModelsConfig, fake_provider: bool) -> dict[str, ProviderAdapter]:
    if fake_provider:
        fake = FakeProviderAdapter(
            default_response=(
                "# Daily AI & Tech Brief\n\nSummary generated locally (FAKE_PROVIDER=1)."
            )
        )
        return {k: fake for k in cfg.providers}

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
    return adapters


async def _fetch_watchlist_items(
    pool,
    tenant_id: UUID,
    *,
    max_per_feed: int = 3,
    max_total: int = 16,
) -> tuple[list[ConnectorItem], int]:
    async with tenant_transaction(pool, tenant_id) as conn:
        cur = await conn.execute(
            """
            SELECT source_kind, identifier, label
            FROM watchlists
            WHERE is_enabled = TRUE
            ORDER BY last_polled_at ASC NULLS FIRST, created_at ASC
            LIMIT 20
            """
        )
        rows = [(str(r[0]), str(r[1]), str(r[2])) for r in await cur.fetchall()]

    items: list[ConnectorItem] = []
    errors = 0
    for kind, ident, label in rows:
        try:
            if kind in ("ARXIV", "ARXIV_CAT"):
                fetched = await fetch_arxiv_category(ident, max_results=max_per_feed)
                items.extend(fetched[:max_per_feed])
            elif kind in ("RSS", "RSS_FEED"):
                fetched, _, _ = await fetch_rss_feed(ident, feed_label=label)
                items.extend(fetched[:max_per_feed])
            elif kind in ("GITHUB", "GITHUB_REPO"):
                fetched, _, _ = await fetch_github_releases(ident)
                items.extend(fetched[:max_per_feed])
            elif kind in ("YOUTUBE", "YT_CHANNEL"):
                vids = await fetch_channel_rss(ident)
                for v in vids[:max_per_feed]:
                    items.append(
                        ConnectorItem(
                            source_kind="YOUTUBE",
                            external_id=v.video_id,
                            url=v.url,
                            title=v.title,
                            text=v.description or v.title,
                            origin_org=label,
                            authority_tier=2,
                        )
                    )
        except Exception:
            errors += 1
            continue

    deduped = _dedup_items(items)
    return deduped[:max_total], errors


async def run_observe() -> int:
    settings = load_settings()
    cfg = load_models_config()
    tenant_id = settings.nexus_default_tenant_id

    admin_pool = create_async_pool(settings.database_url_admin, min_size=1, max_size=2)
    pool = create_async_pool(settings.database_url_pooled, min_size=1, max_size=4)
    await admin_pool.open()
    await pool.open()
    try:
        await sync_provider_buckets(admin_pool, cfg)
        active_keys = list(cfg.providers.keys())
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE provider_buckets SET is_disabled = TRUE "
                "WHERE NOT (provider_key = ANY(%s::text[]))",
                (active_keys,),
            )

        items, fetch_errors = await _fetch_watchlist_items(pool, tenant_id)
        if not items:
            print(json.dumps({"ok": False, "reason": "NO_ITEMS_FETCHED", "errors": fetch_errors}))
            return 1

        adapters = _build_adapters(cfg, fake_provider=settings.fake_provider)
        gw = InferenceGateway(pool, cfg, adapters) if adapters else None

        run_id, stats = await run_daily_briefing_pipeline(
            pool,
            gw,
            tenant_id,
            items,
            query_text="Latest AI models, tools, frameworks, and research papers",
            worker_id="local-pulse-observe",
        )

        # Run cross-family W4_AUDITOR on top extracted claims when real gateway active.
        if gw is not None and not settings.fake_provider:
            async with tenant_transaction(pool, tenant_id) as conn:
                ccur = await conn.execute(
                    "SELECT id FROM claims WHERE audited_by_family IS NULL "
                    "ORDER BY recorded_at DESC LIMIT 6"
                )
                claim_ids = [UUID(str(r[0])) for r in await ccur.fetchall()]
            if claim_ids:
                with contextlib.suppress(Exception):
                    await run_w4_auditor(pool, gw, tenant_id, claim_ids, run_id=run_id)

        async with tenant_transaction(pool, tenant_id) as conn:
            acur = await conn.execute(
                "SELECT id FROM artifacts "
                "WHERE run_id = %s AND artifact_type = 'DAILY_BRIEFING_REPORT'",
                (run_id,),
            )
            if await acur.fetchone() is None:
                lines = [
                    "# Today's AI & Tech Brief",
                    "",
                    "Fresh updates collected from your watchlists:",
                    "",
                ]
                for it in items:
                    lines.append(
                    f"- **[{it.title}]({it.url})** ({it.origin_org or it.source_kind})"
                )
                report = {
                    "report_markdown": "\n".join(lines),
                    "coverage_report": {"sources_scanned": len(items), "degraded": True},
                }
                serialized = json.dumps(report)
                await conn.execute(
                    """
                    INSERT INTO artifacts (
                        tenant_id, run_id, artifact_type, content_hash,
                        payload, content_json, byte_size
                    ) VALUES (%s, %s, 'DAILY_BRIEFING_REPORT', %s, %s::jsonb, %s::jsonb, %s)
                    ON CONFLICT (tenant_id, content_hash) DO NOTHING
                    """,
                    (
                        tenant_id,
                        run_id,
                        f"briefing:{run_id.hex}",
                        serialized,
                        serialized,
                        len(serialized.encode("utf-8")),
                    ),
                )

        print(
            json.dumps(
                {
                    "ok": True,
                    "run_id": str(run_id),
                    "items_fetched": len(items),
                    "fetch_errors": fetch_errors,
                    "adapters_active": len(adapters),
                    "stats": stats,
                },
                sort_keys=True,
            )
        )
        return 0
    finally:
        await pool.close()
        await admin_pool.close()


def main() -> None:
    if sys.platform == "win32":
        rc = asyncio.run(
            run_observe(),
            loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
        )
    else:
        rc = asyncio.run(run_observe())
    sys.exit(rc)


if __name__ == "__main__":
    main()
