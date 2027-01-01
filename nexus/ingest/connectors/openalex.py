"""Batched OpenAlex enrichment connector (up to 50 DOIs/IDs per call)."""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import quote

import httpx

from nexus.ingest.http_safe import safe_fetch

OPENALEX_WORKS_URL = "https://api.openalex.org/works"
MAX_BATCH_SIZE = 50


def parse_openalex_works(payload_bytes: bytes) -> list[dict[str, Any]]:
    """Extract citation counts, authors, institutions, and venue from OpenAlex JSON."""
    data = json.loads(payload_bytes.decode("utf-8"))
    out: list[dict[str, Any]] = []
    for work in data.get("results", []):
        if not isinstance(work, dict):
            continue
        authors: list[str] = []
        institutions: set[str] = set()
        for auth in work.get("authorships", []) or []:
            if not isinstance(auth, dict):
                continue
            author_obj = auth.get("author") or {}
            if author_obj.get("display_name"):
                authors.append(str(author_obj["display_name"]))
            for inst in auth.get("institutions", []) or []:
                if isinstance(inst, dict) and inst.get("display_name"):
                    institutions.add(str(inst["display_name"]))
        primary_loc = work.get("primary_location") or {}
        source_obj = primary_loc.get("source") or {}
        out.append(
            {
                "id": str(work.get("id") or ""),
                "doi": str(work.get("doi") or ""),
                "title": str(work.get("title") or ""),
                "cited_by_count": int(work.get("cited_by_count") or 0),
                "publication_year": work.get("publication_year"),
                "authors": authors,
                "institutions": sorted(institutions),
                "venue": str(source_obj.get("display_name") or ""),
            }
        )
    return out


async def fetch_openalex_batch(
    identifiers: list[str],
    *,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    """Batch-enrich up to 50 DOIs/OpenAlex IDs using pipe-separated filter calls."""
    if not identifiers:
        return []
    mailto = os.getenv("ARXIV_CONTACT_EMAIL", "")
    results: list[dict[str, Any]] = []

    for start in range(0, len(identifiers), MAX_BATCH_SIZE):
        batch = identifiers[start : start + MAX_BATCH_SIZE]
        pipe_filter = "|".join(batch)
        url = (
            f"{OPENALEX_WORKS_URL}?filter=doi:{quote(pipe_filter, safe='|/:.')}"
            f"&per-page={len(batch)}"
        )
        if mailto:
            url += f"&mailto={quote(mailto)}"
        res = await safe_fetch(url, client=client)
        results.extend(parse_openalex_works(res.content))
    return results
