"""RSS/Atom connector using conditional ETag/Last-Modified, feedparser, and trafilatura."""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import feedparser
import httpx
import trafilatura

from nexus.ingest.connectors.base import ConnectorItem
from nexus.ingest.http_safe import safe_fetch

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def strip_html(raw: str) -> str:
    """Strip HTML tags and decode HTML entities cleanly."""
    unescaped = html.unescape(raw)
    no_tags = _HTML_TAG_RE.sub(" ", unescaped)
    return " ".join(no_tags.split())


def _extract_article_text(url: str, fallback_html: str) -> str:
    extracted = trafilatura.extract(fallback_html, include_tables=True, url=url)
    return strip_html(extracted or fallback_html)


def parse_rss_feed(
    xml_bytes: bytes,
    *,
    feed_label: str = "RSS",
    etag: str | None = None,
    last_modified: str | None = None,
) -> list[ConnectorItem]:
    """Parse RSS/Atom bytes into normalized ConnectorItem entries."""
    parsed = feedparser.parse(xml_bytes)
    items: list[ConnectorItem] = []
    for entry in parsed.entries:
        link = str(entry.get("link") or "").strip()
        title = str(entry.get("title") or "").strip()
        summary = str(entry.get("summary") or entry.get("description") or "").strip()
        if not link or not title:
            continue
        published_at: datetime | None = None
        if entry.get("published"):
            try:
                published_at = parsedate_to_datetime(str(entry["published"])).astimezone(UTC)
            except (TypeError, ValueError):
                published_at = None
        text = _extract_article_text(link, summary) if "<" in summary else strip_html(summary)
        items.append(
            ConnectorItem(
                source_kind="RSS",
                external_id=str(entry.get("id") or link),
                url=link,
                title=title,
                text=text,
                published_at=published_at,
                origin_org=feed_label,
                authority_tier=2,
                etag=etag,
                last_modified=last_modified,
            )
        )
    return items


async def fetch_rss_feed(
    url: str,
    *,
    feed_label: str = "RSS",
    etag: str | None = None,
    last_modified: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> tuple[list[ConnectorItem], str | None, str | None]:
    """Fetch an RSS feed conditionally and return (items, new_etag, new_last_modified)."""
    res = await safe_fetch(url, etag=etag, last_modified=last_modified, client=client)
    if res.not_modified:
        return [], res.etag, res.last_modified
    items = parse_rss_feed(
        res.content,
        feed_label=feed_label,
        etag=res.etag,
        last_modified=res.last_modified,
    )
    return items, res.etag, res.last_modified
