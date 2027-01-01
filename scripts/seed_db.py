"""Idempotent database seed: default tenant, provider_buckets, and starter watchlists."""

from __future__ import annotations

import asyncio
import selectors
import sys
from pathlib import Path
from typing import Any

import yaml

from nexus.config import PROJECT_ROOT, load_models_config, load_settings
from nexus.db.session import create_async_pool, tenant_transaction
from nexus.gateway.quota import sync_provider_buckets


async def seed_database() -> None:
    settings = load_settings()
    models_cfg = load_models_config()
    watchlists_path: Path = PROJECT_ROOT / "config" / "watchlists_seed.yaml"
    wl_data: dict[str, Any] = yaml.safe_load(watchlists_path.read_text(encoding="utf-8"))

    admin_pool = create_async_pool(settings.database_url_admin, min_size=1, max_size=2)
    await admin_pool.open()
    try:
        # 1) Default tenant.
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                """
                INSERT INTO tenants (id, slug, display_name)
                VALUES (%s, 'default', 'Default Workspace')
                ON CONFLICT (id) DO NOTHING
                """,
                (settings.nexus_default_tenant_id,),
            )

        # 2) Sync provider_buckets from config/models.yaml.
        await sync_provider_buckets(admin_pool, models_cfg)

        # 3) Load starter watchlists idempotently.
        tid = settings.nexus_default_tenant_id
        entries: list[tuple[str, str, str, int]] = []
        for cat in wl_data.get("arxiv_categories", []):
            entries.append(
                ("ARXIV", str(cat["code"]), str(cat["label"]), int(cat["cadence_hours"]))
            )
        for feed in wl_data.get("rss_feeds", []):
            entries.append(("RSS", str(feed["url"]), str(feed["name"]), int(feed["cadence_hours"])))
        for repo in wl_data.get("github_repos", []):
            entries.append(
                ("GITHUB", str(repo["repo"]), str(repo["repo"]), int(repo["cadence_hours"]))
            )
        for ch in wl_data.get("youtube_channels", []):
            entries.append(
                ("YOUTUBE", str(ch["channel_id"]), str(ch["label"]), int(ch["cadence_hours"]))
            )

        async with tenant_transaction(admin_pool, tid) as conn:
            for source_kind, identifier, label, cadence in entries:
                await conn.execute(
                    """
                    INSERT INTO watchlists
                        (tenant_id, source_kind, identifier, label, cadence_hours)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, source_kind, identifier) DO NOTHING
                    """,
                    (tid, source_kind, identifier, label, cadence),
                )
        print(
            f"Seeded tenant={tid}, providers={len(models_cfg.providers)}, "
            f"watchlists={len(entries)}"
        )
    finally:
        await admin_pool.close()


def main() -> None:
    if sys.platform == "win32":
        asyncio.run(
            seed_database(),
            loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
        )
    else:
        asyncio.run(seed_database())


if __name__ == "__main__":
    main()
