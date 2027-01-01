"""Localhost long-polling Telegram bot runner (zero public webhook required)."""

from __future__ import annotations

import argparse
import asyncio
import os
import selectors
import sys

import httpx
from dotenv import load_dotenv

from nexus.api.ephemeral_chat import EphemeralChatStore
from nexus.api.telegram import handle_telegram_update
from nexus.config import load_models_config, load_settings
from nexus.db.session import create_async_pool
from nexus.gateway.adapters.base import ProviderAdapter
from nexus.gateway.adapters.gemini import GeminiRestAdapter
from nexus.gateway.adapters.openai_compat import OpenAICompatAdapter
from nexus.gateway.service import InferenceGateway

load_dotenv()


def _build_gateway(pool) -> InferenceGateway | None:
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


async def _poll_loop(*, clear_webhook: bool) -> None:
    settings = load_settings()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("TELEGRAM_BOT_TOKEN not set in .env; exiting.")
        return

    pool = create_async_pool(settings.database_url_pooled, min_size=1, max_size=4)
    await pool.open()
    gw = _build_gateway(pool)
    chat_store = EphemeralChatStore()
    offset = 0

    async with httpx.AsyncClient(timeout=40.0) as http:
        if clear_webhook:
            await http.post(f"https://api.telegram.org/bot{token}/deleteWebhook")
        print("Telegram local long-polling bot active. Press Ctrl+C to stop.")
        try:
            while True:
                r = await http.get(
                    f"https://api.telegram.org/bot{token}/getUpdates",
                    params={"timeout": 30, "offset": offset},
                    timeout=40.0,
                )
                if r.status_code != 200:
                    continue
                for upd in r.json().get("result", []):
                    offset = max(offset, int(upd.get("update_id", 0)) + 1)
                    await handle_telegram_update(
                        upd,
                        pool=pool,
                        gateway=gw,
                        tenant_id=settings.nexus_default_tenant_id,
                        chat_store=chat_store,
                        bot_token=token,
                        http_client=http,
                    )
        finally:
            await pool.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="NEXUS local Telegram long-polling bot")
    parser.add_argument("--local", action="store_true", help="Clear webhook and run locally")
    args = parser.parse_args()

    coro = _poll_loop(clear_webhook=args.local)
    if sys.platform == "win32":
        asyncio.run(
            coro,
            loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
        )
    else:
        asyncio.run(coro)


if __name__ == "__main__":
    main()
