"""Programmable FakeProviderAdapter for deterministic tests and chaos engineering."""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from nexus.gateway.adapters.base import HeaderQuotaHint, ProviderAdapter, ProviderRawResponse
from nexus.gateway.errors import (
    AuthRevokedError,
    RateLimitError,
    TransientProviderError,
)


@dataclass
class FakeScriptStep:
    """Single scripted outcome returned by FakeProviderAdapter."""

    content: str = '{"ok": true}'
    prompt_tokens: int = 50
    completion_tokens: int = 50
    latency_sec: float = 0.0
    error: Exception | None = None
    status_code: int | None = None
    retry_after_sec: float | None = None


class FakeProviderAdapter(ProviderAdapter):
    """Scriptable adapter tracking call counts and peak concurrency."""

    def __init__(
        self,
        default_response: str | Callable[[str, str], str] = '{"ok": true}',
    ) -> None:
        self._default_response = default_response
        self._scripts: dict[str, deque[FakeScriptStep]] = defaultdict(deque)
        self._global_script: deque[FakeScriptStep] = deque()
        self.call_counts: dict[str, int] = defaultdict(int)
        self.total_calls: int = 0
        self.current_inflight: int = 0
        self.peak_inflight: int = 0
        self.calls: list[dict[str, Any]] = []
        self._lock = asyncio.Lock()

    def queue_step(self, step: FakeScriptStep, provider_key: str | None = None) -> None:
        if provider_key is None:
            self._global_script.append(step)
        else:
            self._scripts[provider_key].append(step)

    def queue_rate_limit(
        self,
        retry_after_sec: float = 1.0,
        provider_key: str | None = None,
    ) -> None:
        self.queue_step(
            FakeScriptStep(
                error=RateLimitError(retry_after_sec=retry_after_sec),
                status_code=429,
                retry_after_sec=retry_after_sec,
            ),
            provider_key=provider_key,
        )

    def queue_server_error(self, status_code: int = 500, provider_key: str | None = None) -> None:
        self.queue_step(
            FakeScriptStep(
                error=TransientProviderError(
                    f"Simulated HTTP {status_code}",
                    status_code=status_code,
                ),
                status_code=status_code,
            ),
            provider_key=provider_key,
        )

    def queue_auth_error(self, status_code: int = 401, provider_key: str | None = None) -> None:
        self.queue_step(
            FakeScriptStep(
                error=AuthRevokedError(f"Simulated HTTP {status_code}", status_code=status_code),
                status_code=status_code,
            ),
            provider_key=provider_key,
        )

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
        timeout_sec: float = 60.0,
    ) -> ProviderRawResponse:
        _ = max_output_tokens
        start = time.monotonic()
        async with self._lock:
            self.total_calls += 1
            self.call_counts[provider_key] += 1
            self.current_inflight += 1
            if self.current_inflight > self.peak_inflight:
                self.peak_inflight = self.current_inflight
            self.calls.append(
                {
                    "provider_key": provider_key,
                    "model_family": model_family,
                    "model_slug": model_slug,
                    "prompt": prompt,
                }
            )
            step: FakeScriptStep | None = None
            if self._scripts[provider_key]:
                step = self._scripts[provider_key].popleft()
            elif self._global_script:
                step = self._global_script.popleft()

        try:
            if step is not None:
                if step.latency_sec > 0:
                    await asyncio.sleep(step.latency_sec)
                if step.error is not None:
                    raise step.error
                content = step.content
                ptok = step.prompt_tokens
                ctok = step.completion_tokens
                hint = HeaderQuotaHint(retry_after_sec=step.retry_after_sec)
            else:
                if callable(self._default_response):
                    content = self._default_response(provider_key, prompt)
                else:
                    content = self._default_response
                ptok = max(1, len(prompt) // 4)
                ctok = max(1, len(content) // 4)
                hint = HeaderQuotaHint()

            latency_ms = int((time.monotonic() - start) * 1000)
            return ProviderRawResponse(
                provider_key=provider_key,
                model_family=model_family,
                model_slug=model_slug,
                content=content,
                prompt_tokens=ptok,
                completion_tokens=ctok,
                latency_ms=latency_ms,
                quota_hint=hint,
            )
        finally:
            async with self._lock:
                self.current_inflight = max(0, self.current_inflight - 1)
