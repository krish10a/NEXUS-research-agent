"""Register and verify Telegram webhook against production Vercel endpoint."""

from __future__ import annotations

import os
import sys

import httpx
from dotenv import load_dotenv

load_dotenv()


def main() -> int:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
    base_url = (
        sys.argv[1].rstrip("/")
        if len(sys.argv) > 1
        else "https://nexus-research-agent-two.vercel.app"
    )
    if not token or not secret:
        print("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_WEBHOOK_SECRET")
        return 1

    webhook_url = f"{base_url}/api/v1/telegram/webhook"
    with httpx.Client(timeout=20.0) as client:
        set_resp = client.post(
            f"https://api.telegram.org/bot{token}/setWebhook",
            json={
                "url": webhook_url,
                "secret_token": secret,
                "allowed_updates": ["message"],
                "drop_pending_updates": False,
            },
        )
        print("setWebhook:", set_resp.json())
        info_resp = client.get(f"https://api.telegram.org/bot{token}/getWebhookInfo")
        info = info_resp.json()
        res = info.get("result") or {}
        print(
            "getWebhookInfo:",
            {
                "ok": info.get("ok"),
                "url": res.get("url"),
                "pending_update_count": res.get("pending_update_count"),
                "last_error_message": res.get("last_error_message"),
            },
        )
    return 0 if info.get("ok") and res.get("url") == webhook_url else 1


if __name__ == "__main__":
    raise SystemExit(main())
