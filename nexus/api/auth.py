"""API authentication: API keys + HMAC-signed GitHub OAuth session cookie."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from uuid import UUID

from fastapi import Cookie, Header, HTTPException, Request, status

SESSION_COOKIE_NAME = "nexus_session"
CSRF_COOKIE_NAME = "nexus_oauth_state"
SESSION_TTL_SEC = 7 * 24 * 3600


@dataclass(frozen=True)
class AuthContext:
    """Verified caller identity bound to exactly one tenant_id."""

    tenant_id: UUID
    token_label: str
    auth_mode: str = "api_key"
    login: str | None = None


def _get_session_secret() -> bytes:
    secret = os.getenv("SESSION_SECRET", "").strip()
    if not secret:
        # Ephemeral dev fallback when unset (never used in production deploys).
        secret = os.getenv("NEXUS_ADMIN_API_KEY", "nexus-dev-ephemeral-secret")
    return secret.encode("utf-8")


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(raw: str) -> bytes:
    padding = "=" * ((4 - len(raw) % 4) % 4)
    return base64.urlsafe_b64decode(raw + padding)


def sign_token(payload: dict[str, object]) -> str:
    """Sign a JSON payload with HMAC-SHA256."""
    raw_json = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body = _b64url_encode(raw_json)
    sig = hmac.new(_get_session_secret(), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64url_encode(sig)}"


def verify_signed_token(token: str) -> dict[str, object] | None:
    """Verify HMAC-SHA256 token signature and optional exp claim."""
    parts = token.split(".", 1)
    if len(parts) != 2:
        return None
    body, sig_b64 = parts
    expected = hmac.new(_get_session_secret(), body.encode("ascii"), hashlib.sha256).digest()
    try:
        actual = _b64url_decode(sig_b64)
    except Exception:
        return None
    if not hmac.compare_digest(actual, expected):
        return None
    try:
        data = json.loads(_b64url_decode(body).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    exp = data.get("exp")
    if isinstance(exp, (int, float)) and time.time() > float(exp):
        return None
    return data


def create_session_cookie_value(tenant_id: UUID, login: str) -> str:
    """Create a 7-day signed session cookie bound to tenant_id and GitHub login."""
    return sign_token(
        {
            "tid": str(tenant_id),
            "login": login,
            "mode": "github_oauth",
            "exp": int(time.time()) + SESSION_TTL_SEC,
        }
    )


def create_csrf_state_token() -> str:
    """Create a 10-minute signed OAuth CSRF state token."""
    return sign_token(
        {
            "nonce": secrets.token_hex(16),
            "exp": int(time.time()) + 600,
        }
    )


def is_github_oauth_configured() -> bool:
    """Return True when both GitHub OAuth client ID and secret are configured."""
    return bool(
        os.getenv("GITHUB_OAUTH_CLIENT_ID", "").strip()
        and os.getenv("GITHUB_OAUTH_CLIENT_SECRET", "").strip()
    )


def _load_api_key_map() -> dict[str, UUID]:
    raw_json = os.getenv("NEXUS_API_KEYS_JSON", "").strip()
    key_map: dict[str, UUID] = {}
    if raw_json:
        parsed = json.loads(raw_json)
        if isinstance(parsed, dict):
            for tok, tid_str in parsed.items():
                key_map[str(tok)] = UUID(str(tid_str))

    admin_key = os.getenv("NEXUS_ADMIN_API_KEY", "").strip()
    default_tenant = os.getenv(
        "NEXUS_DEFAULT_TENANT_ID",
        "00000000-0000-0000-0000-000000000001",
    )
    if admin_key:
        key_map.setdefault(admin_key, UUID(default_tenant))
    return key_map


def is_local_dev_mode() -> bool:
    """Return True when GitHub OAuth is unconfigured and running on localhost."""
    if is_github_oauth_configured():
        return False
    return os.getenv("NEXUS_LOCAL_DEV", "1").strip() == "1"


def resolve_optional_auth(
    x_nexus_key: str | None,
    authorization: str | None,
    nexus_session: str | None,
    *,
    host: str | None = None,
) -> AuthContext | None:
    """Resolve AuthContext from signed session cookie, API key, or local dev mode."""
    token: str | None = x_nexus_key
    if not token and authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()

    if token:
        key_map = _load_api_key_map()
        tenant_id = key_map.get(token)
        if tenant_id is not None:
            return AuthContext(
                tenant_id=tenant_id,
                token_label=token[:8],
                auth_mode="api_key",
                login=None,
            )

    if nexus_session:
        data = verify_signed_token(nexus_session)
        if data and data.get("tid"):
            login = str(data.get("login") or "")
            return AuthContext(
                tenant_id=UUID(str(data["tid"])),
                token_label=f"gh:{login}"[:16],
                auth_mode="github_oauth",
                login=login,
            )

    # Localhost dev fallback: only when GitHub OAuth is NOT configured and request is local.
    if host and host.split(":", 1)[0].lower() in ("localhost", "127.0.0.1") and is_local_dev_mode():
        default_tenant = os.getenv(
            "NEXUS_DEFAULT_TENANT_ID",
            "00000000-0000-0000-0000-000000000001",
        )
        return AuthContext(
            tenant_id=UUID(default_tenant),
            token_label="local-dev",
            auth_mode="local_dev",
            login="local-dev",
        )
    return None


def require_auth(
    request: Request,
    x_nexus_key: str | None = Header(default=None, alias="X-NEXUS-KEY"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    nexus_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
) -> AuthContext:
    """Validate API key, signed GitHub OAuth cookie, or localhost dev mode."""
    host = request.headers.get("host")
    ctx = resolve_optional_auth(x_nexus_key, authorization, nexus_session, host=host)
    if ctx is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "UNAUTHORIZED",
                "message": "Authentication required.",
                "retry_after_sec": None,
            },
        )
    return ctx


def require_cron_or_admin_auth(
    x_nexus_key: str | None = Header(default=None, alias="X-NEXUS-KEY"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> bool:
    """Authenticate Vercel Cron heartbeat via CRON_SECRET or admin API key."""
    cron_secret = os.getenv("CRON_SECRET", "").strip()
    if cron_secret and authorization == f"Bearer {cron_secret}":
        return True
    ctx = resolve_optional_auth(x_nexus_key, authorization, None)
    if ctx is not None:
        return True
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={
            "code": "UNAUTHORIZED",
            "message": "Invalid cron or admin credentials.",
            "retry_after_sec": None,
        },
    )
