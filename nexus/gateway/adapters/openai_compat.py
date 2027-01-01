"""Async httpx adapter for OpenAI-compatible endpoints (NVIDIA NIM, Groq, Ollama)."""

from __future__ import annotations

import os
import re
import time
from typing import Any

import httpx

from nexus.gateway.adapters.base import HeaderQuotaHint, ProviderAdapter, ProviderRawResponse
from nexus.gateway.errors import (
    AuthRevokedError,
    RateLimitError,
    TransientProviderError,
)

_THINK_CLOSED_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_UNCLOSED_RE = re.compile(r"<think>.*?(?=\{)", re.DOTALL | re.IGNORECASE)


def strip_think_tags(text: str) -> str:
    """Strip closed <think>...</think> and unclosed <think>... before JSON output."""
    cleaned = _THINK_CLOSED_RE.sub("", text)
    if "<think>" in cleaned.lower():
        cleaned = _THINK_UNCLOSED_RE.sub("", cleaned)
    return cleaned.strip()


def _parse_float_header(headers: httpx.Headers, name: str) -> float | None:
    raw = headers.get(name)
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        # Handle Go-style durations such as "1.5s" or "120ms".
        m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(ms|s|m)", raw.strip())
        if not m:
            return None
        val = float(m.group(1))
        unit = m.group(2)
        if unit == "ms":
            return val / 1000.0
        if unit == "m":
            return val * 60.0
        return val


def _parse_int_header(headers: httpx.Headers, name: str) -> int | None:
    raw = headers.get(name)
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def parse_quota_headers(headers: httpx.Headers) -> HeaderQuotaHint:
    """Extract rate-limit hints from OpenAI-compatible response headers."""
    return HeaderQuotaHint(
        retry_after_sec=_parse_float_header(headers, "retry-after"),
        remaining_requests=_parse_int_header(headers, "x-ratelimit-remaining-requests"),
        remaining_tokens=_parse_int_header(headers, "x-ratelimit-remaining-tokens"),
        reset_requests_sec=_parse_float_header(headers, "x-ratelimit-reset-requests"),
    )


class OpenAICompatAdapter(ProviderAdapter):
    """Calls OpenAI-compatible chat completions endpoints via async httpx."""

    def __init__(
        self,
        *,
        base_urls: dict[str, str],
        api_key_envs: dict[str, str | None],
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_urls = base_urls
        self._api_key_envs = api_key_envs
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
        max_output_tokens: int | None = None,
        timeout_sec: float = 90.0,
    ) -> ProviderRawResponse:
        base_url = self._base_urls[provider_key].rstrip("/")
        if provider_key == "local:ollama" and not base_url.endswith("/v1"):
            url = f"{base_url}/v1/chat/completions"
        else:
            url = f"{base_url}/chat/completions"

        headers: dict[str, str] = {"Content-Type": "application/json"}
        key_env = self._api_key_envs.get(provider_key)
        if key_env:
            api_key = os.getenv(key_env, "")
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"

        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, Any] = {
            "model": model_slug,
            "messages": messages,
            "temperature": 0.0,
            "max_tokens": min(12000, max_output_tokens) if max_output_tokens else 4096,
        }
        if response_schema is not None:
            payload["response_format"] = {"type": "json_object"}

        start = time.monotonic()
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=timeout_sec)
        try:
            resp = await client.post(url, json=payload, headers=headers, timeout=timeout_sec)
        except httpx.TimeoutException as exc:
            raise TransientProviderError(f"Timeout calling {provider_key}: {exc}") from exc
        except httpx.HTTPError as exc:
            raise TransientProviderError(f"HTTP error calling {provider_key}: {exc}") from exc

        latency_ms = int((time.monotonic() - start) * 1000)
        hint = parse_quota_headers(resp.headers)

        if resp.status_code in (401, 403):
            if owns_client:
                await client.aclose()
            raise AuthRevokedError(
                f"Auth revoked for {provider_key}: HTTP {resp.status_code}",
                status_code=resp.status_code,
            )
        if resp.status_code == 429:
            if owns_client:
                await client.aclose()
            raise RateLimitError(
                retry_after_sec=hint.retry_after_sec or 5.0,
                message=f"Rate limited by {provider_key}",
            )
        if resp.status_code >= 400:
            if owns_client:
                await client.aclose()
            raise TransientProviderError(
                f"Error from {provider_key}: HTTP {resp.status_code}",
                status_code=resp.status_code,
            )

        data = resp.json()
        choices = data.get("choices") or []
        content = ""
        finish_reason: str | None = None
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = strip_think_tags(str(msg.get("content") or ""))
            fr = choices[0].get("finish_reason")
            finish_reason = str(fr) if fr else None
        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or max(1, len(prompt) // 4))
        completion_tokens = int(usage.get("completion_tokens") or max(1, len(content) // 4))

        # Auto-continue once if prose hit token limit mid-sentence.
        if finish_reason == "length" and response_schema is None and content:
            try:
                cont_msgs = [
                    *messages,
                    {"role": "assistant", "content": content},
                    {
                        "role": "user",
                        "content": (
                            "Continue cleanly from where you stopped and finish the report "
                            "completely (including <<<FOLLOW_UPS>>> JSON if requested)."
                        ),
                    },
                ]
                cont_payload = {
                    **payload,
                    "messages": cont_msgs,
                    "max_tokens": min(6000, max_output_tokens or 4096),
                }
                cont_resp = await client.post(
                    url, json=cont_payload, headers=headers, timeout=timeout_sec
                )
                if cont_resp.status_code == 200:
                    c_data = cont_resp.json()
                    c_choices = c_data.get("choices") or []
                    if c_choices and isinstance(c_choices[0], dict):
                        c_msg = c_choices[0].get("message") or {}
                        tail = strip_think_tags(str(c_msg.get("content") or ""))
                        if tail:
                            content = f"{content}\n{tail}".strip()
                        c_fr = c_choices[0].get("finish_reason")
                        finish_reason = str(c_fr) if c_fr else finish_reason
                    c_usage = c_data.get("usage") or {}
                    prompt_tokens += int(c_usage.get("prompt_tokens") or 0)
                    completion_tokens += int(c_usage.get("completion_tokens") or 0)
            except Exception:
                pass
        if owns_client:
            await client.aclose()

        return ProviderRawResponse(
            provider_key=provider_key,
            model_family=model_family,
            model_slug=model_slug,
            content=content,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            finish_reason=finish_reason,
            quota_hint=hint,
        )
