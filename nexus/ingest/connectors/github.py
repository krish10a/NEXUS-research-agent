"""GitHub releases connector supporting conditional ETag fetches."""

from __future__ import annotations

import json
from datetime import datetime

import httpx

from nexus.ingest.connectors.base import ConnectorItem
from nexus.ingest.http_safe import safe_fetch


def parse_github_releases(payload_bytes: bytes, repo: str) -> list[ConnectorItem]:
    """Parse GitHub REST releases JSON into normalized ConnectorItem records."""
    data = json.loads(payload_bytes.decode("utf-8"))
    items: list[ConnectorItem] = []
    for rel in data:
        if not isinstance(rel, dict):
            continue
        html_url = str(rel.get("html_url") or "").strip()
        tag = str(rel.get("tag_name") or "").strip()
        name = str(rel.get("name") or tag).strip()
        body = str(rel.get("body") or "").strip()
        if not html_url or not tag:
            continue
        published_raw = str(rel.get("published_at") or "").strip()
        published_at: datetime | None = None
        if published_raw:
            try:
                published_at = datetime.fromisoformat(published_raw.replace("Z", "+00:00"))
            except ValueError:
                published_at = None
        items.append(
            ConnectorItem(
                source_kind="GITHUB",
                external_id=f"{repo}@{tag}",
                url=html_url,
                title=f"{repo} release {name}",
                text=body or f"Released {tag} for {repo}.",
                published_at=published_at,
                origin_org=repo.split("/", 1)[0],
                authority_tier=1,
                metadata={"repo": repo, "tag": tag, "prerelease": bool(rel.get("prerelease"))},
            )
        )
    return items


async def fetch_github_releases(
    repo: str,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> tuple[list[ConnectorItem], str | None, str | None]:
    """Fetch GitHub repository releases via safe_fetch with conditional ETag support."""
    url = f"https://api.github.com/repos/{repo}/releases?per_page=10"
    res = await safe_fetch(url, etag=etag, last_modified=last_modified, client=client)
    if res.not_modified:
        return [], res.etag, res.last_modified
    return parse_github_releases(res.content, repo), res.etag, res.last_modified
