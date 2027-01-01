"""Async httpx adapter for Gemini REST generateContent endpoint."""

from __future__ import annotations

import base64
import os
import time
from typing import Any

import httpx

from nexus.gateway.adapters.base import HeaderQuotaHint, ProviderAdapter, ProviderRawResponse
from nexus.gateway.errors import (
    AuthRevokedError,
    RateLimitError,
    TransientProviderError,
)


class GeminiRestAdapter(ProviderAdapter):
    """Calls Gemini REST generateContent supporting JSON schema, YouTube URLs, and PNG vision."""

    def __init__(
        self,
        *,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        api_key_env: str = "GEMINI_API_KEY",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key_env = api_key_env
        self._client = client

    async def invoke(
        self,
        *,
        provider_key: str,
        model_family: str,
        model_slug: str,
        prompt: str,
        system_prompt: str | None = None,
        response_schema: dict[str, Any] | None = None,
        media_url: str | None = None,
        inline_png_bytes: bytes | None = None,
        max_output_tokens: int | None = None,
        timeout_sec: float = 60.0,
    ) -> ProviderRawResponse:
        _ = max_output_tokens
        api_key = os.getenv(self._api_key_env, "")
        url = f"{self._base_url}/models/{model_slug}:generateContent"
        params = {"key": api_key} if api_key else {}

        parts: list[dict[str, Any]] = []
        if media_url:
            parts.append({"file_data": {"file_uri": media_url}})
        if inline_png_bytes is not None:
            parts.append(
                {
                    "inline_data": {
                        "mime_type": "image/png",
                        "data": base64.b64encode(inline_png_bytes).decode("ascii"),
                    }
                }
            )
        parts.append({"text": prompt})

        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": parts}],
        }
        if system_prompt:
            payload["system_instruction"] = {"parts": [{"text": system_prompt}]}
        if response_schema is not None:
            payload["generationConfig"] = {
                "responseMimeType": "application/json",
                "responseSchema": response_schema,
                "temperature": 0.0,
            }

        start = time.monotonic()
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=timeout_sec)
        try:
            resp = await client.post(url, json=payload, params=params, timeout=timeout_sec)
        except httpx.TimeoutException as exc:
            raise TransientProviderError(f"Timeout calling {provider_key}: {exc}") from exc
        except httpx.HTTPError as exc:
            raise TransientProviderError(f"HTTP error calling {provider_key}: {exc}") from exc
        finally:
            if owns_client:
                await client.aclose()

        latency_ms = int((time.monotonic() - start) * 1000)
        retry_after_raw = resp.headers.get("retry-after")
        retry_after: float | None = None
        if retry_after_raw:
            try:
                retry_after = float(retry_after_raw)
            except ValueError:
                retry_after = None
        hint = HeaderQuotaHint(retry_after_sec=retry_after)

        if resp.status_code in (401, 403):
            raise AuthRevokedError(
                f"Auth revoked for {provider_key}: HTTP {resp.status_code}",
                status_code=resp.status_code,
            )
        if resp.status_code == 429:
            raise RateLimitError(
                retry_after_sec=retry_after or 5.0,
                message=f"Rate limited by {provider_key}",
            )
        if resp.status_code >= 500 or resp.status_code >= 400:
            raise TransientProviderError(
                f"Error from {provider_key}: HTTP {resp.status_code}",
                status_code=resp.status_code,
            )

        data = resp.json()
        candidates = data.get("candidates") or []
        content = ""
        if candidates and isinstance(candidates[0], dict):
            c_parts = (candidates[0].get("content") or {}).get("parts") or []
            content = "".join(str(p.get("text") or "") for p in c_parts if isinstance(p, dict))

        usage = data.get("usageMetadata") or {}
        prompt_tokens = int(usage.get("promptTokenCount") or max(1, len(prompt) // 4))
        completion_tokens = int(usage.get("candidatesTokenCount") or max(1, len(content) // 4))

        return ProviderRawResponse(
            provider_key=provider_key,
            model_family=model_family,
            model_slug=model_slug,
            content=content,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            quota_hint=hint,
        )
