"""arXiv Atom connector with 3.2s politeness spacing."""

from __future__ import annotations

import asyncio
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import quote_plus

import httpx

from nexus.ingest.connectors.base import ConnectorItem
from nexus.ingest.http_safe import safe_fetch

ARXIV_API_URL = "https://export.arxiv.org/api/query"
MIN_INTERVAL_SEC = 3.2
_ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}
_last_request_ts = 0.0


def parse_arxiv_atom(xml_bytes: bytes) -> list[ConnectorItem]:
    """Parse arXiv Atom XML payload into normalized ConnectorItem records."""
    root = ET.fromstring(xml_bytes)
    items: list[ConnectorItem] = []
    for entry in root.findall("atom:entry", _ATOM_NS):
        raw_id = (entry.findtext("atom:id", default="", namespaces=_ATOM_NS) or "").strip()
        title = " ".join((entry.findtext("atom:title", default="", namespaces=_ATOM_NS)).split())
        summary = " ".join(
            (entry.findtext("atom:summary", default="", namespaces=_ATOM_NS)).split()
        )
        published_raw = (
            entry.findtext("atom:published", default="", namespaces=_ATOM_NS) or ""
        ).strip()
        published_at: datetime | None = None
        if published_raw:
            try:
                published_at = datetime.fromisoformat(published_raw.replace("Z", "+00:00"))
            except ValueError:
                published_at = None
        authors = [
            (a.findtext("atom:name", default="", namespaces=_ATOM_NS) or "").strip()
            for a in entry.findall("atom:author", _ATOM_NS)
        ]
        if raw_id and title:
            items.append(
                ConnectorItem(
                    source_kind="ARXIV",
                    external_id=raw_id,
                    url=raw_id,
                    title=title,
                    text=summary,
                    authors=[a for a in authors if a],
                    published_at=published_at,
                    origin_org="arXiv",
                    authority_tier=1,
                )
            )
    return items


async def fetch_arxiv_category(
    category: str,
    *,
    max_results: int = 10,
    client: httpx.AsyncClient | None = None,
) -> list[ConnectorItem]:
    """Fetch recent papers for an arXiv category respecting 3.2s politeness spacing."""
    global _last_request_ts
    now = time.monotonic()
    wait = MIN_INTERVAL_SEC - (now - _last_request_ts)
    if wait > 0:
        await asyncio.sleep(wait)
    _last_request_ts = time.monotonic()

    query = quote_plus(f"cat:{category}")
    url = (
        f"{ARXIV_API_URL}?search_query={query}"
        f"&sortBy=submittedDate&sortOrder=descending&max_results={max_results}"
    )
    res = await safe_fetch(url, client=client)
    return parse_arxiv_atom(res.content)
