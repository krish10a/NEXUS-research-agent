"""URL canonicalization, SimHash-64 deduplication, clustering, and COI tagging."""

from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from uuid import UUID, uuid4

_STRIP_PARAMS: frozenset[str] = frozenset({"fbclid", "gclid", "ref", "source", "mc_cid", "mc_eid"})
_ARXIV_PDF_RE = re.compile(
    r"^/(?:pdf|abs)/([0-9]{4}\.[0-9]{4,5})(?:v[0-9]+)?(?:\.pdf)?$",
    re.IGNORECASE,
)
_ARXIV_ID_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf)/|arxiv:)([0-9]{4}\.[0-9]{4,5})",
    re.IGNORECASE,
)
_DOI_RE = re.compile(r"\b(10\.[0-9]{4,9}/[-._;()/:A-Z0-9]+)\b", re.IGNORECASE)
_GITHUB_REPO_RE = re.compile(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def canonicalize_url(url: str) -> str:
    """Normalize URLs by stripping tracking params/fragments and canonicalizing arXiv PDFs."""
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path

    if netloc in ("arxiv.org", "www.arxiv.org"):
        netloc = "arxiv.org"
        match = _ARXIV_PDF_RE.match(path)
        if match:
            path = f"/abs/{match.group(1)}"

    query_items = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _STRIP_PARAMS
    ]
    query_items.sort()
    clean_query = urlencode(query_items)
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urlunparse((scheme, netloc, path, "", clean_query, ""))


def extract_root_domain(url: str) -> str:
    """Extract normalized root domain from a URL."""
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    parts = host.split(".")
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def sha256_text(text: str) -> str:
    """Return lowercase hex SHA-256 digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def simhash64(text: str) -> int:
    """Compute signed 64-bit SimHash over word tokens (compatible with Postgres BIGINT)."""
    tokens = _TOKEN_RE.findall(text.lower())
    if not tokens:
        return 0
    weights = [0] * 64
    for tok in tokens:
        h = int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest(), "big")
        for bit in range(64):
            if (h >> bit) & 1:
                weights[bit] += 1
            else:
                weights[bit] -= 1
    out = 0
    for bit in range(64):
        if weights[bit] > 0:
            out |= 1 << bit
    # Convert unsigned 64-bit int to signed 64-bit int for PostgreSQL BIGINT.
    if out >= (1 << 63):
        out -= 1 << 64
    return out


def hamming_distance(a: int, b: int) -> int:
    """Compute Hamming distance between two 64-bit SimHash values."""
    mask = (1 << 64) - 1
    return ((a & mask) ^ (b & mask)).bit_count()


def extract_outbound_primary_ids(text: str) -> list[str]:
    """Extract canonical outbound primary identifiers (arXiv IDs, DOIs, GitHub repos)."""
    ids: set[str] = set()
    for m in _ARXIV_ID_RE.findall(text):
        ids.add(f"arxiv:{m.lower()}")
    for m in _DOI_RE.findall(text):
        ids.add(f"doi:{m.rstrip('.,;)').lower()}")
    for m in _GITHUB_REPO_RE.findall(text):
        ids.add(f"github:{m.rstrip('/').removesuffix('.git').lower()}")
    return sorted(ids)


def detect_coi(root_domain: str | None, origin_org: str | None, subject_text: str) -> bool:
    """Flag potential conflict of interest when source domain/org matches subject text."""
    subject_lower = subject_text.lower()
    if origin_org:
        org_clean = origin_org.strip().lower()
        if len(org_clean) >= 3 and org_clean in subject_lower:
            return True
    if root_domain:
        stem = root_domain.lower().split(".", 1)[0]
        if len(stem) >= 4 and re.search(rf"\b{re.escape(stem)}\b", subject_lower):
            return True
    return False


_ARXIV_BASE_RE = re.compile(r"([0-9]{4}\.[0-9]{4,5})(?:v[0-9]+)?", re.IGNORECASE)
_GITHUB_RELEASE_RE = re.compile(r"github\.com/([^/]+/[^/]+)/releases/tag/([^/?#]+)", re.IGNORECASE)


def _is_distinct_github_release(url_a: str, url_b: str) -> bool:
    """Return True if both URLs are GitHub release tags for the same repo with DIFFERENT tags."""
    ma = _GITHUB_RELEASE_RE.search(url_a)
    mb = _GITHUB_RELEASE_RE.search(url_b)
    if not (ma and mb):
        return False
    return ma.group(1).lower() == mb.group(1).lower() and ma.group(2).lower() != mb.group(2).lower()


async def resolve_corroboration_cluster(
    cursor: Any,
    tenant_id: UUID | str,
    canonical_url: str,
    simhash_val: int,
    outbound_ids: list[str],
    *,
    authority_tier: int = 3,
    hamming_threshold: int = 3,
    lookback_days: int = 14,
) -> tuple[UUID, bool]:
    """Link near-duplicate or derivative sources to one shared corroboration_cluster_id.

    Never collapses distinct GitHub release tags (e.g., 0.13.16 vs 0.14.0).
    Returns (cluster_id, is_canonical_rep).
    """
    tid = UUID(str(tenant_id))
    url_ids = extract_outbound_primary_ids(canonical_url)
    all_primary_ids = sorted(set(outbound_ids) | set(url_ids))

    await cursor.execute(
        """
        SELECT id, corroboration_cluster_id, simhash_64, outbound_primary_ids,
               authority_tier, canonical_url
        FROM sources
        WHERE tenant_id = %s
          AND ingested_at >= clock_timestamp() - make_interval(days => %s)
        ORDER BY authority_tier ASC, ingested_at ASC
        """,
        (tid, lookback_days),
    )
    rows = await cursor.fetchall()

    best_cluster: UUID | None = None
    best_existing_tier = 999
    for row in rows:
        existing_url = str(row[5] or "")
        if _is_distinct_github_release(canonical_url, existing_url):
            continue
        existing_cluster = UUID(str(row[1])) if row[1] is not None else UUID(str(row[0]))
        existing_simhash = int(row[2]) if row[2] is not None else None
        existing_ids = set(row[3] or [])
        existing_tier = int(row[4]) if row[4] is not None else 3
        existing_url_ids = set(extract_outbound_primary_ids(existing_url))

        shared_primary = bool(set(all_primary_ids) & (existing_ids | existing_url_ids))
        near_dup = (
            existing_simhash is not None
            and simhash_val != 0
            and hamming_distance(simhash_val, existing_simhash) <= hamming_threshold
        )
        if shared_primary or near_dup:
            best_cluster = existing_cluster
            best_existing_tier = min(best_existing_tier, existing_tier)
            break

    if best_cluster is None:
        return uuid4(), True
    return best_cluster, authority_tier < best_existing_tier
