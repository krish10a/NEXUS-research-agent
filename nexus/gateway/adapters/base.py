"""Abstract provider adapter contracts inside nexus/gateway/adapters/."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class HeaderQuotaHint:
    """Rate-limit hints parsed from provider HTTP response headers."""

    retry_after_sec: float | None = None
    remaining_requests: int | None = None
    remaining_tokens: int | None = None
    reset_requests_sec: float | None = None


@dataclass(frozen=True)
class ProviderRawResponse:
    """Normalized raw response returned by any concrete provider adapter."""

    provider_key: str
    model_family: str
    model_slug: str
    content: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int
    media_sec: int = 0
    finish_reason: str | None = None
    quota_hint: HeaderQuotaHint = field(default_factory=HeaderQuotaHint)


class ProviderAdapter(ABC):
    """Base interface implemented by all provider adapters."""

    @abstractmethod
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
        """Execute a single inference call against the backing provider."""
