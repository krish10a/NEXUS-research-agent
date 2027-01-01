"""Live provider model discovery & 15-token JSON probe (never prints API keys)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from typing import Any

import httpx
from dotenv import load_dotenv

load_dotenv()

NIM_BASE = "https://integrate.api.nvidia.com/v1"
GROQ_BASE = "https://api.groq.com/openai/v1"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"

CANDIDATES: list[tuple[str, str, list[str], float]] = [
    ("nim:kimi_pro", "nim", ["moonshotai/kimi-k3.1-pro"], 45.0),
    ("nim:minimax_flash", "nim", ["minimaxai/minimax-m3.1-flash"], 45.0),
    ("nim:nemotron_ultra", "nim", ["nvidia/nemotron-3-ultra-550b-a55b"], 45.0),
    ("nim:glm_flash", "nim", ["z-ai/glm-5-3-flash", "z-ai/glm-5.3-flash"], 20.0),
    ("nim:inkling_small", "nim", ["thinkingmachines/inkling-2-small"], 20.0),
    ("nim:step_preview", "nim", ["stepfun-ai/step-5-preview"], 20.0),
    ("groq:qwen", "groq", ["qwen/qwen3.8-27b"], 20.0),
    ("groq:gpt_oss_120b", "groq", ["openai/gpt-oss-120b"], 25.0),
    ("groq:gpt_oss_20b", "groq", ["openai/gpt-oss-20b"], 20.0),
    ("groq:guard", "groq", ["meta-llama/llama-prompt-guard-2-86m"], 15.0),
    ("gemini:flash", "gemini", ["gemini-3.8-flash", "gemini-2.5-flash"], 25.0),
    ("gemini:lite", "gemini", ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite"], 20.0),
]


async def _list_models(http: httpx.AsyncClient, provider: str, key: str) -> set[str]:
    if not key:
        return set()
    try:
        if provider == "nim":
            r = await http.get(f"{NIM_BASE}/models", headers={"Authorization": f"Bearer {key}"})
            if r.status_code == 200:
                return {str(m["id"]) for m in r.json().get("data", []) if "id" in m}
        elif provider == "groq":
            r = await http.get(f"{GROQ_BASE}/models", headers={"Authorization": f"Bearer {key}"})
            if r.status_code == 200:
                return {str(m["id"]) for m in r.json().get("data", []) if "id" in m}
        elif provider == "gemini":
            r = await http.get(f"{GEMINI_BASE}/models", params={"key": key})
            if r.status_code == 200:
                out = set()
                for m in r.json().get("models", []):
                    name = str(m.get("name", ""))
                    if name.startswith("models/"):
                        name = name[len("models/") :]
                    if name:
                        out.add(name)
                return out
    except Exception:
        pass
    return set()


async def _probe_one(
    http: httpx.AsyncClient,
    provider: str,
    model_id: str,
    key: str,
    timeout_sec: float,
) -> tuple[str, int, bool]:
    start = time.monotonic()
    prompt = 'Return valid JSON only: {"ok": true}'
    try:
        if provider == "gemini":
            r = await http.post(
                f"{GEMINI_BASE}/models/{model_id}:generateContent",
                params={"key": key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "maxOutputTokens": 20,
                        "responseMimeType": "application/json",
                    },
                },
                timeout=timeout_sec,
            )
            ms = int((time.monotonic() - start) * 1000)
            if r.status_code != 200:
                return f"HTTP_{r.status_code}", ms, False
            text = (
                (r.json().get("candidates") or [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            )
        else:
            base = NIM_BASE if provider == "nim" else GROQ_BASE
            body: dict[str, Any] = {
                "model": model_id,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 20,
                "temperature": 0.0,
            }
            if "guard" not in model_id:
                body["response_format"] = {"type": "json_object"}
            r = await http.post(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json=body,
                timeout=timeout_sec,
            )
            ms = int((time.monotonic() - start) * 1000)
            if r.status_code != 200:
                return f"HTTP_{r.status_code}", ms, False
            text = ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""

        if "guard" in model_id:
            return "OK", ms, True
        try:
            json.loads(text.strip())
            return "OK", ms, True
        except Exception:
            return "OK", ms, ("{" in text and "}" in text)
    except httpx.TimeoutException:
        return "TIMEOUT", int((time.monotonic() - start) * 1000), False
    except Exception as exc:
        return f"ERR_{type(exc).__name__}", int((time.monotonic() - start) * 1000), False


async def main() -> None:
    keys = {
        "nim": os.getenv("NVIDIA_NIM_API_KEY", "").strip(),
        "groq": os.getenv("GROQ_API_KEY", "").strip(),
        "gemini": os.getenv("GEMINI_API_KEY", "").strip(),
    }
    print("key | exact_id | status | ms | json_ok")
    print("--- | --- | --- | --- | ---")
    async with httpx.AsyncClient(timeout=30.0) as http:
        model_lists = {
            p: await _list_models(http, p, keys[p]) for p in ("nim", "groq", "gemini")
        }
        for label, provider, aliases, timeout_sec in CANDIDATES:
            key = keys[provider]
            if not key:
                print(f"{label} | {aliases[0]} | NO_KEY | 0 | False")
                continue
            avail = model_lists[provider]
            matched = next((a for a in aliases if a in avail), None)
            if matched is None:
                print(f"{label} | {aliases[0]} | NOT_LISTED | 0 | False")
                continue
            status_s, ms, json_ok = await _probe_one(http, provider, matched, key, timeout_sec)
            print(f"{label} | {matched} | {status_s} | {ms} | {json_ok}")


if __name__ == "__main__":
    asyncio.run(main())
    sys.exit(0)
