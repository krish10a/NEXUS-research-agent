"""NEXUS v4.0 Truth Firewall (Layers 1, 3, 4, 6, and 7).

LLMs never set epistemic_status directly and never emit confidence percentages.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.db.session import tenant_transaction
from nexus.ingest.dedup import detect_coi
from nexus.schemas.core import ExtractedClaim, ExtractionBatchOutput

Pool = AsyncConnectionPool[AsyncConnection[Any]]

_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"system\s+prompt", re.IGNORECASE),
    re.compile(r"disregard\s+(?:your|the)\s+(?:rules|instructions)", re.IGNORECASE),
    re.compile(r"<\s*/?\s*untrusted_data_", re.IGNORECASE),
    re.compile(r"\byou\s+are\s+now\b", re.IGNORECASE),
)

_CLAIM_TAG_RE = re.compile(
    r"\[claim:([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\]"
)
_QUOTE_TRANSLATE = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u00a0": " ",
    }
)


class CitationAuditError(ValueError):
    """Raised when synthesized prose cites a non-existent or cross-tenant claim UUID."""


@dataclass(frozen=True)
class QuoteVerificationResult:
    """Result of Layer 3 verbatim quote span verification."""

    verified: bool
    char_start: int | None
    char_end: int | None


# --- Layer 1: Prompt Injection Defense ---


def wrap_untrusted_content(
    text: str,
    source_id: UUID | str,
    *,
    nonce: str | None = None,
) -> tuple[str, str]:
    """Wrap untrusted external content in randomized XML nonce delimiter tags."""
    tag_nonce = nonce or secrets.token_hex(8)
    wrapped = (
        f'<untrusted_data_{tag_nonce} source_id="{source_id}">\n'
        f"{text}\n"
        f"</untrusted_data_{tag_nonce}>"
    )
    return wrapped, tag_nonce


def screen_prompt_injection(text: str) -> bool:
    """Return True if text matches common prompt-injection heuristics."""
    return any(pattern.search(text) for pattern in _INJECTION_PATTERNS)


# --- Layer 3: Verbatim Quote Span Verification ---


def _normalize_text(text: str) -> str:
    return " ".join(text.translate(_QUOTE_TRANSLATE).lower().split())


def verify_verbatim_span(quote_excerpt: str, chunk_content: str) -> QuoteVerificationResult:
    """Verify quote_excerpt exists inside chunk_content via exact or >=92% token alignment."""
    norm_quote = _normalize_text(quote_excerpt)
    norm_chunk = _normalize_text(chunk_content)
    if not norm_quote or not norm_chunk:
        return QuoteVerificationResult(False, None, None)

    # Exact substring check on raw text first for exact character offsets.
    raw_idx = chunk_content.find(quote_excerpt)
    if raw_idx != -1:
        return QuoteVerificationResult(True, raw_idx, raw_idx + len(quote_excerpt))

    # Normalized substring check.
    norm_idx = norm_chunk.find(norm_quote)
    if norm_idx != -1:
        return QuoteVerificationResult(True, norm_idx, norm_idx + len(norm_quote))

    # Contiguous token sliding-window check (>= 92% token match).
    q_tokens = norm_quote.split()
    c_tokens = norm_chunk.split()
    if len(q_tokens) < 3 or len(c_tokens) < len(q_tokens):
        return QuoteVerificationResult(False, None, None)

    win = len(q_tokens)
    best_ratio = 0.0
    best_pos = -1
    for i in range(len(c_tokens) - win + 1):
        matches = sum(1 for a, b in zip(q_tokens, c_tokens[i : i + win], strict=True) if a == b)
        ratio = matches / win
        if ratio > best_ratio:
            best_ratio = ratio
            best_pos = i
            if ratio == 1.0:
                break

    if best_ratio >= 0.92 and best_pos >= 0:
        start_char = len(" ".join(c_tokens[:best_pos]))
        end_char = start_char + len(" ".join(c_tokens[best_pos : best_pos + win]))
        return QuoteVerificationResult(True, start_char, end_char)

    return QuoteVerificationResult(False, None, None)


# --- Layer 4: Claim Admission Gate ---


async def admit_extracted_claims(
    pool: Pool,
    tenant_id: UUID | str,
    batch: ExtractionBatchOutput,
    *,
    extracted_by_family: str,
    modality: str = "TEXT",
    coverage_mode: str | None = None,
) -> tuple[int, int]:
    """Verify and admit extracted claims through Layers 3 & 4.

    Returns (admitted_count, rejected_count).
    """
    tid = UUID(str(tenant_id))
    if coverage_mode == "TRANSCRIPT_ONLY" and modality in ("VISUAL_SLIDE", "VISUAL_CODE"):
        return 0, len(batch.claims)

    admitted = 0
    rejected = 0

    async with tenant_transaction(pool, tid) as conn:
        scur = await conn.execute(
            "SELECT root_domain, origin_org FROM sources WHERE id = %s",
            (batch.source_id,),
        )
        srow = await scur.fetchone()
        if srow is None:
            return 0, len(batch.claims)
        root_domain = str(srow[0]) if srow[0] is not None else None
        origin_org = str(srow[1]) if srow[1] is not None else None

        ccur = await conn.execute(
            "SELECT id, text_content FROM source_chunks "
            "WHERE source_id = %s ORDER BY chunk_index ASC",
            (batch.source_id,),
        )
        chunks = [(UUID(str(r[0])), str(r[1])) for r in await ccur.fetchall()]

        for claim in batch.claims:
            matched_chunk_id: UUID | None = None
            verified_span: QuoteVerificationResult | None = None
            for cid, content in chunks:
                res = verify_verbatim_span(claim.quote_excerpt, content)
                if res.verified:
                    matched_chunk_id = cid
                    verified_span = res
                    break

            if verified_span is None or not verified_span.verified:
                rejected += 1
                continue

            claim_id = await _upsert_claim_and_evidence(
                conn,
                tid,
                batch.source_id,
                matched_chunk_id,
                claim,
                verified_span,
                extracted_by_family=extracted_by_family,
                modality=modality,
                root_domain=root_domain,
                origin_org=origin_org,
            )
            await recompute_epistemic_status_conn(conn, claim_id)
            admitted += 1

    return admitted, rejected


async def _upsert_claim_and_evidence(
    conn: AsyncConnection[Any],
    tenant_id: UUID,
    source_id: UUID,
    chunk_id: UUID | None,
    claim: ExtractedClaim,
    span: QuoteVerificationResult,
    *,
    extracted_by_family: str,
    modality: str,
    root_domain: str | None,
    origin_org: str | None,
) -> UUID:
    subject_id: UUID | None = None
    if claim.subject_name:
        ecur = await conn.execute(
            """
            SELECT id FROM entities
            WHERE tenant_id = %s AND lower(canonical_name) = lower(%s)
            LIMIT 1
            """,
            (tenant_id, claim.subject_name.strip()),
        )
        erow = await ecur.fetchone()
        if erow is not None:
            subject_id = UUID(str(erow[0]))
        else:
            ic = await conn.execute(
                """
                INSERT INTO entities (tenant_id, canonical_name, entity_type)
                VALUES (%s, %s, 'CONCEPT')
                RETURNING id
                """,
                (tenant_id, claim.subject_name.strip()),
            )
            subject_id = UUID(str((await ic.fetchone())[0]))

    coi_flag = detect_coi(root_domain, origin_org, claim.statement)

    ccur = await conn.execute(
        """
        SELECT id FROM claims
        WHERE tenant_id = %s AND lower(statement) = lower(%s)
        LIMIT 1
        """,
        (tenant_id, claim.statement.strip()),
    )
    crow = await ccur.fetchone()
    if crow is not None:
        claim_id = UUID(str(crow[0]))
    else:
        ins = await conn.execute(
            """
            INSERT INTO claims (
                tenant_id, subject_entity_id, statement, claim_type,
                epistemic_status, extracted_by_family, coi_flag
            ) VALUES (%s, %s, %s, %s, 'SOURCE_ATTRIBUTED', %s, %s)
            RETURNING id
            """,
            (
                tenant_id,
                subject_id,
                claim.statement.strip(),
                claim.claim_type,
                extracted_by_family,
                coi_flag,
            ),
        )
        claim_id = UUID(str((await ins.fetchone())[0]))

    # Idempotent evidence insertion for same (claim, source, quote_excerpt).
    ev_cur = await conn.execute(
        """
        SELECT id FROM claim_evidence
        WHERE claim_id = %s AND source_id = %s AND quote_excerpt = %s
        LIMIT 1
        """,
        (claim_id, source_id, claim.quote_excerpt),
    )
    if await ev_cur.fetchone() is None:
        await conn.execute(
            """
            INSERT INTO claim_evidence (
                tenant_id, claim_id, source_id, chunk_id, quote_excerpt,
                quote_verified, char_start, char_end, stance, modality, coi_flag
            ) VALUES (%s, %s, %s, %s, %s, TRUE, %s, %s, %s, %s, %s)
            """,
            (
                tenant_id,
                claim_id,
                source_id,
                chunk_id,
                claim.quote_excerpt,
                span.char_start,
                span.char_end,
                claim.stance,
                modality,
                coi_flag,
            ),
        )
    return claim_id


# --- Layer 6: Deterministic Epistemic Status Engine ---


async def recompute_epistemic_status_conn(
    conn: AsyncConnection[Any],
    claim_id: UUID | str,
) -> str:
    """Recompute claim epistemic_status strictly from verified DB evidence."""
    cid = UUID(str(claim_id))
    ccur = await conn.execute(
        "SELECT is_inference FROM claims WHERE id = %s",
        (cid,),
    )
    crow = await ccur.fetchone()
    if crow is None:
        raise ValueError(f"Claim '{cid}' not found.")
    is_inference = bool(crow[0])

    ecur = await conn.execute(
        """
        SELECT
            ce.stance,
            ce.modality,
            ce.coi_flag,
            s.corroboration_cluster_id,
            s.id AS source_id,
            s.root_domain,
            s.authority_tier
        FROM claim_evidence ce
        JOIN sources s ON s.id = ce.source_id
        WHERE ce.claim_id = %s
          AND ce.quote_verified = TRUE
        """,
        (cid,),
    )
    rows = await ecur.fetchall()

    support_clusters: set[str] = set()
    support_domains: set[str] = set()
    contradict_clusters: set[str] = set()
    has_non_coi_t1_t2 = False
    has_reproduced = False
    has_experiment = False

    for stance, modality, coi_flag, cluster_id, source_id, root_domain, authority_tier in rows:
        stance_s = str(stance)
        mod_s = str(modality or "TEXT")
        cluster_key = str(cluster_id or source_id)
        domain_key = str(root_domain or source_id).lower()
        tier = int(authority_tier or 3)

        if stance_s == "REPRODUCES" and mod_s == "EXPERIMENT":
            has_reproduced = True
        if mod_s == "EXPERIMENT":
            has_experiment = True

        if stance_s in ("SUPPORTS", "REPRODUCES"):
            support_clusters.add(cluster_key)
            support_domains.add(domain_key)
            if (not bool(coi_flag)) and tier <= 2:
                has_non_coi_t1_t2 = True
        elif stance_s in ("CONTRADICTS", "REFUTES"):
            contradict_clusters.add(cluster_key)

    indep_cluster_count = len(support_clusters)
    contradiction_count = len(contradict_clusters)

    if has_reproduced:
        status = "REPRODUCED_EMPIRICALLY"
    elif support_clusters and contradict_clusters and (
        len(support_clusters | contradict_clusters) >= 2
    ):
        status = "DISPUTED"
    elif (
        indep_cluster_count >= 2
        and len(support_domains) >= 2
        and has_non_coi_t1_t2
        and contradiction_count == 0
    ):
        status = "INDEPENDENTLY_CORROBORATED"
    elif has_experiment:
        status = "OBSERVED_FACT"
    elif is_inference:
        status = "MODEL_INFERENCE"
    else:
        status = "SOURCE_ATTRIBUTED"

    await conn.execute(
        """
        UPDATE claims
        SET epistemic_status = %s,
            indep_cluster_count = %s,
            contradiction_count = %s
        WHERE id = %s
        """,
        (status, indep_cluster_count, contradiction_count, cid),
    )
    return status


async def recompute_epistemic_status(
    pool: Pool,
    tenant_id: UUID | str,
    claim_id: UUID | str,
) -> str:
    """Tenant-scoped wrapper around recompute_epistemic_status_conn."""
    tid = UUID(str(tenant_id))
    async with tenant_transaction(pool, tid) as conn:
        return await recompute_epistemic_status_conn(conn, claim_id)


# --- Layer 7: Citation Compiler & Grounding Audit ---


async def compile_and_audit_citations(
    pool: Pool,
    tenant_id: UUID | str,
    report_markdown: str,
    *,
    sources_scanned: int = 0,
    rejected_quotes: int = 0,
    deferred_branches: int = 0,
    models_used: list[str] | None = None,
) -> str:
    """Verify every [claim:<uuid>] citation exists for tenant_id and append coverage audit."""
    tid = UUID(str(tenant_id))
    cited_ids = sorted(set(_CLAIM_TAG_RE.findall(report_markdown)))

    if cited_ids:
        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute(
                "SELECT id::text FROM claims WHERE id = ANY(%s::uuid[])",
                (cited_ids,),
            )
            found = {str(r[0]) for r in await cur.fetchall()}
        missing = sorted(set(cited_ids) - found)
        if missing:
            raise CitationAuditError(
                f"Report cites unknown or cross-tenant claim UUIDs: {missing}"
            )

    models_str = ", ".join(sorted(set(models_used or []))) or "none"
    coverage_section = (
        "\n\n## Coverage, Modality & Gaps\n"
        f"- Sources scanned: {sources_scanned}\n"
        f"- Verified citations: {len(cited_ids)}\n"
        f"- Rejected unverified quotes: {rejected_quotes}\n"
        f"- Deferred branches: {deferred_branches}\n"
        f"- Models used: {models_str}\n"
    )
    return report_markdown.rstrip() + coverage_section
