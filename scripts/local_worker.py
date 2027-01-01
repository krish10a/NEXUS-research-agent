"""Pull-only outbound TLS local worker CLI (zero inbound ports)."""

from __future__ import annotations

import argparse
import asyncio
import selectors
import sys

from nexus.config import load_models_config, load_settings
from nexus.control_plane.runner import HandlerRegistry, run_worker_slice
from nexus.db.session import create_async_pool


async def _run_local_worker(profile: str, slice_sec: int, concurrency: int) -> None:
    settings = load_settings()
    _ = load_models_config()
    pool = create_async_pool(settings.database_url_pooled, min_size=1, max_size=max(2, concurrency))
    await pool.open()
    try:
        registry = HandlerRegistry()
        stats = await run_worker_slice(
            pool,
            settings.nexus_default_tenant_id,
            registry,
            worker_id=f"local-worker:{profile}",
            soft_deadline_sec=float(slice_sec),
            local_concurrency=concurrency,
        )
        print(f"profile={profile} stats={stats}")
    finally:
        await pool.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="NEXUS v4.0 pull-only local worker")
    parser.add_argument("--profile", default="local-fallback")
    parser.add_argument("--slice-sec", type=int, default=300)
    parser.add_argument("--concurrency", type=int, default=2)
    args = parser.parse_args()

    coro = _run_local_worker(args.profile, args.slice_sec, args.concurrency)
    if sys.platform == "win32":
        asyncio.run(
            coro,
            loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
        )
    else:
        asyncio.run(coro)


if __name__ == "__main__":
    main()
