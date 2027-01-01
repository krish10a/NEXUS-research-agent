"""SSRF-safe asynchronous HTTP fetcher with DNS pre-resolution and redirect validation."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpx

ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})
ALLOWED_MIME_PREFIXES: tuple[str, ...] = (
    "text/html",
    "text/plain",
    "text/xml",
    "application/xml",
    "application/atom+xml",
    "application/rss+xml",
    "application/json",
    "application/xhtml+xml",
)
MAX_HTML_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 3
DEFAULT_TIMEOUT_SEC = 15.0


class SSRFBlockedError(ValueError):
    """Raised when a URL resolves to a blocked scheme, host, or IP range."""


class FetchError(RuntimeError):
    """Raised when a safe HTTP fetch violates MIME/size/redirect constraints."""


@dataclass(frozen=True)
class SafeFetchResult:
    """Result returned by safe_fetch."""

    url: str
    status_code: int
    content: bytes
    content_type: str
    etag: str | None = None
    last_modified: str | None = None
    not_modified: bool = False


def _is_blocked_ip(ip_str: str) -> bool:
    addr = ipaddress.ip_address(ip_str)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


async def validate_url_ssrf(url: str) -> None:
    """Validate URL scheme and verify all resolved DNS IPs are globally routable."""
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise SSRFBlockedError(f"Blocked URL scheme '{parsed.scheme}'.")
    host = parsed.hostname
    if not host:
        raise SSRFBlockedError(f"URL missing hostname: '{url}'.")

    # Reject literal IP addresses directly if blocked.
    try:
        if _is_blocked_ip(host):
            raise SSRFBlockedError(f"Blocked IP address '{host}'.")
        return
    except ValueError:
        pass

    lower_host = host.lower()
    if lower_host in ("localhost", "localhost.localdomain") or lower_host.endswith(".local"):
        raise SSRFBlockedError(f"Blocked local hostname '{host}'.")

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"DNS resolution failed for '{host}': {exc}") from exc

    if not infos:
        raise SSRFBlockedError(f"DNS returned no addresses for '{host}'.")

    for info in infos:
        sockaddr = info[4]
        ip_str = str(sockaddr[0])
        if _is_blocked_ip(ip_str):
            raise SSRFBlockedError(f"Host '{host}' resolved to blocked IP '{ip_str}'.")


def _mime_allowed(content_type: str) -> bool:
    if not content_type:
        return True
    base = content_type.split(";", 1)[0].strip().lower()
    return any(base == prefix or base.startswith(prefix) for prefix in ALLOWED_MIME_PREFIXES)


async def safe_fetch(
    url: str,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    max_bytes: int = MAX_HTML_BYTES,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    client: httpx.AsyncClient | None = None,
) -> SafeFetchResult:
    """Fetch a URL safely, validating DNS on initial request and every redirect hop."""
    current_url = url
    headers: dict[str, str] = {"User-Agent": "NEXUS/4.0 (+https://example.invalid/nexus)"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout_sec, follow_redirects=False)
    try:
        for _ in range(MAX_REDIRECTS + 1):
            await validate_url_ssrf(current_url)
            async with http.stream(
                "GET", current_url, headers=headers, timeout=timeout_sec
            ) as resp:
                if resp.status_code == 304:
                    return SafeFetchResult(
                        url=current_url,
                        status_code=304,
                        content=b"",
                        content_type="",
                        etag=resp.headers.get("etag") or etag,
                        last_modified=resp.headers.get("last-modified") or last_modified,
                        not_modified=True,
                    )
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location")
                    if not location:
                        raise FetchError(f"Redirect without Location header from '{current_url}'.")
                    current_url = urljoin(current_url, location)
                    continue

                ctype = resp.headers.get("content-type", "")
                if not _mime_allowed(ctype):
                    raise FetchError(f"Disallowed MIME type '{ctype}' from '{current_url}'.")

                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise FetchError(
                            f"Response from '{current_url}' exceeded {max_bytes} byte cap."
                        )
                return SafeFetchResult(
                    url=current_url,
                    status_code=resp.status_code,
                    content=bytes(buf),
                    content_type=ctype,
                    etag=resp.headers.get("etag"),
                    last_modified=resp.headers.get("last-modified"),
                )
        raise FetchError(f"Exceeded max redirects ({MAX_REDIRECTS}) fetching '{url}'.")
    finally:
        if owns_client:
            await http.aclose()
