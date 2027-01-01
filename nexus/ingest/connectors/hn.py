"""Hacker News Algolia connector with score threshold filtering."""

from __future__ import annotations

import json
from datetime import datetime
from urllib.parse import quote_plus

import httpx

from nexus.ingest.connectors.base import ConnectorItem
from nexus.ingest.http_safe import safe_fetch

HN_ALGOLIA_URL = "https://hn.algolia.com/api/v1/search_by_date"


def parse_hn_hits(payload_bytes: bytes, *, min_points: int = 50) -> list[ConnectorItem]:
    """Parse HN Algolia JSON response, retaining stories at or above min_points."""
    data = json.loads(payload_bytes.decode("utf-8"))
    items: list[ConnectorItem] = []
    for hit in data.get("hits", []):
        if not isinstance(hit, dict):
            continue
        points = int(hit.get("points") or 0)
        if points < min_points:
            continue
        title = str(hit.get("title") or "").strip()
        object_id = str(hit.get("objectID") or "").strip()
        url = str(hit.get("url") or f"https://news.ycombinator.com/item?id={object_id}").strip()
        if not title or not object_id:
            continue
        created_raw = str(hit.get("created_at") or "").strip()
        published_at: datetime | None = None
        if created_raw:
            try:
                published_at = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
            except ValueError:
                published_at = None
        items.append(
            ConnectorItem(
                source_kind="WEB",
                external_id=f"hn:{object_id}",
                url=url,
                title=title,
                text=str(hit.get("story_text") or title),
                authors=[str(hit["author"])] if hit.get("author") else [],
                published_at=published_at,
                origin_org="Hacker News",
                authority_tier=3,
                metadata={"points": points, "num_comments": int(hit.get("num_comments") or 0)},
            )
        )
    return items


async def fetch_hn_stories(
    query: str,
    *,
    min_points: int = 50,
    hits_per_page: int = 20,
    client: httpx.AsyncClient | None = None,
) -> list[ConnectorItem]:
    """Fetch recent HN stories matching query above min_points."""
    url = (
        f"{HN_ALGOLIA_URL}?query={quote_plus(query)}"
        f"&tags=story&hitsPerPage={hits_per_page}"
    )
    res = await safe_fetch(url, client=client)
    return parse_hn_hits(res.content, min_points=min_points)
