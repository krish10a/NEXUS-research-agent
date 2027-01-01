"""Typed exception hierarchy for the Central Inference Gateway."""

from __future__ import annotations


class GatewayError(RuntimeError):
    """Base error for inference gateway failures."""


class QuotaDeferredError(GatewayError):
    """Raised when no candidate provider currently has quota to execute immediately."""

    def __init__(self, retry_after_sec: float, reason: str) -> None:
        self.retry_after_sec = max(0.05, float(retry_after_sec))
        self.reason = reason
        super().__init__(f"Quota deferred ({reason}), retry_after={self.retry_after_sec:.2f}s")


class RateLimitError(GatewayError):
    """Raised on provider HTTP 429 rate-limit responses."""

    def __init__(self, retry_after_sec: float = 5.0, message: str = "Rate limited") -> None:
        self.retry_after_sec = max(0.05, float(retry_after_sec))
        super().__init__(f"{message} (retry_after={self.retry_after_sec:.2f}s)")


class TransientProviderError(GatewayError):
    """Raised on retryable 5xx or transport/timeout errors."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        self.status_code = status_code
        super().__init__(message)


class AuthRevokedError(GatewayError):
    """Raised on HTTP 401/403; disables provider immediately without retries."""

    def __init__(self, message: str, status_code: int = 401) -> None:
        self.status_code = status_code
        super().__init__(message)


class SchemaValidationError(GatewayError):
    """Raised when LLM output fails JSON parsing and Pydantic validation after repair."""


class BudgetExhaustedError(GatewayError):
    """Raised when a research_run has exhausted its token_budget."""


class CircuitOpenError(GatewayError):
    """Raised when all candidate providers are circuit-broken or disabled."""
