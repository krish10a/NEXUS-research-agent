"""W4 Cross-Family Adversarial Auditor (Truth Firewall Layer 5)."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, ConfigDict

from nexus.db.session import tenant_transaction
from nexus.evidence.firewall import recompute_epistemic_status_conn
from nexus.evidence.memory import supersede_claim
from nexus.gateway.service import InferenceGateway
from nexus.schemas.core import GatewayRequest

Pool = AsyncConnectionPool[AsyncConnection[Any]]

ConflictClassification = Literal[
    "NONE",
    "TRUE_CONTRADICTION",
    "DIFFERENT_CONDITIONS",
    "SUPERSEDES_TEMPORALLY",
]


class AuditVerdict(BaseModel):
    """Structured output returned by the cross-family adversarial auditor."""

    model_config = ConfigDict(extra="forbid")

    entailed: bool = True
    limitations: str | None = None
    conflict_classification: ConflictClassification = "NONE"
    condition_note: str | None = None


async def run_w4_auditor(
    pool: Pool,
    gateway: InferenceGateway,
    tenant_id: UUID | str,
    claim_ids: list[UUID],
    *,
    run_id: UUID | None = None,
    task_id: UUID | None = None,
) -> dict[str, Any]:
    """Audit newly admitted claims using a strictly different model family."""
    tid = UUID(str(tenant_id))
    audited = 0
    contradictions = 0
    superseded = 0
    downgraded = 0
    models_used: set[str] = set()

    for cid in claim_ids:
        async with tenant_transaction(pool, tid) as conn:
            cur = await conn.execute(
                """
                SELECT c.id, c.statement, c.subject_entity_id, c.predicate,
                       c.extracted_by_family, c.claim_type,
                       ce.quote_excerpt, ce.source_id
                FROM claims c
                LEFT JOIN claim_evidence ce ON ce.claim_id = c.id AND ce.quote_verified = TRUE
                WHERE c.id = %s
                ORDER BY ce.created_at ASC
                LIMIT 1
                """,
                (cid,),
            )
            row = await cur.fetchone()
            if row is None:
                continue
            (
                claim_id_raw,
                statement,
                subject_entity_id,
                predicate,
                extracted_family,
                claim_type,
                quote_excerpt,
                evidence_source_id,
            ) = row

            # Find active sibling claims sharing (subject_entity_id, predicate).
            siblings: list[tuple[UUID, str]] = []
            if subject_entity_id is not None:
                scur = await conn.execute(
                    """
                    SELECT id, statement FROM claims
                    WHERE subject_entity_id = %s
                      AND predicate = %s
                      AND id <> %s
                      AND superseded_at IS NULL
                    ORDER BY recorded_at ASC
                    LIMIT 5
                    """,
                    (subject_entity_id, predicate, cid),
                )
                siblings = [(UUID(str(r[0])), str(r[1])) for r in await scur.fetchall()]

        sib_text = (
            "\n".join(f"- [{sid}] {stmt}" for sid, stmt in siblings) if siblings else "None"
        )
        prompt = (
            "Adversarially audit this claim for quote-to-triple entailment and conflicts.\n"
            f"Claim: {statement}\n"
            f"Predicate: {predicate}\n"
            f"Verified Quote: {quote_excerpt or ''}\n"
            f"Active Sibling Claims:\n{sib_text}\n"
            "Return JSON matching AuditVerdict."
        )
        req = GatewayRequest(
            tenant_id=tid,
            run_id=run_id,
            task_id=task_id,
            task_class="adversarial_audit",
            priority_lane="P1_SCHEDULED_BRIEF",
            exclude_model_family=str(extracted_family),
            prompt=prompt,
            system_prompt="You are a skeptical cross-family auditor. Return JSON only.",
            est_tokens=max(256, len(prompt) // 4),
        )
        resp = await gateway.invoke(req, response_model=AuditVerdict)
        if resp.model_family == str(extracted_family):
            raise RuntimeError(
                f"Cross-family invariant violated: extracted and audited by '{resp.model_family}'."
            )
        models_used.add(resp.provider_key)
        verdict = AuditVerdict.model_validate(resp.parsed_json)

        async with tenant_transaction(pool, tid) as conn:
            await conn.execute(
                """
                UPDATE claims
                SET audited_by_family = %s,
                    limitations = COALESCE(%s, limitations)
                WHERE id = %s
                """,
                (resp.model_family, verdict.limitations, claim_id_raw),
            )
            audited += 1

            if not verdict.entailed:
                downgraded += 1
                await conn.execute(
                    """
                    UPDATE claims
                    SET epistemic_status = 'UNVERIFIED',
                        limitations = COALESCE(%s, 'Quote does not strictly entail claim.')
                    WHERE id = %s
                    """,
                    (verdict.limitations, claim_id_raw),
                )

            if siblings:
                older_id, _ = siblings[0]
                a_id, b_id = (
                    (UUID(str(claim_id_raw)), older_id)
                    if UUID(str(claim_id_raw)) < older_id
                    else (older_id, UUID(str(claim_id_raw)))
                )
                if verdict.conflict_classification == "TRUE_CONTRADICTION":
                    await conn.execute(
                        """
                        INSERT INTO claim_contradictions (
                            tenant_id, claim_a_id, claim_b_id, classification, condition_note
                        ) VALUES (%s, %s, %s, 'TRUE_CONTRADICTION', %s)
                        ON CONFLICT (claim_a_id, claim_b_id) DO NOTHING
                        """,
                        (tid, a_id, b_id, verdict.condition_note),
                    )
                    if evidence_source_id is not None and quote_excerpt is not None:
                        await conn.execute(
                            """
                            INSERT INTO claim_evidence (
                                tenant_id, claim_id, source_id, quote_excerpt,
                                quote_verified, stance, modality, coi_flag
                            ) VALUES (%s, %s, %s, %s, TRUE, 'CONTRADICTS', 'TEXT', FALSE)
                            """,
                            (tid, older_id, evidence_source_id, quote_excerpt),
                        )
                    old_ev_cur = await conn.execute(
                        """
                        SELECT source_id, quote_excerpt FROM claim_evidence
                        WHERE claim_id = %s AND quote_verified = TRUE
                        ORDER BY created_at ASC LIMIT 1
                        """,
                        (older_id,),
                    )
                    old_ev = await old_ev_cur.fetchone()
                    if old_ev is not None:
                        await conn.execute(
                            """
                            INSERT INTO claim_evidence (
                                tenant_id, claim_id, source_id, quote_excerpt,
                                quote_verified, stance, modality, coi_flag
                            ) VALUES (%s, %s, %s, %s, TRUE, 'CONTRADICTS', 'TEXT', FALSE)
                            """,
                            (tid, claim_id_raw, old_ev[0], old_ev[1]),
                        )
                    elif evidence_source_id is not None and quote_excerpt is not None:
                        await conn.execute(
                            """
                            INSERT INTO claim_evidence (
                                tenant_id, claim_id, source_id, quote_excerpt,
                                quote_verified, stance, modality, coi_flag
                            ) VALUES (%s, %s, %s, %s, TRUE, 'CONTRADICTS', 'TEXT', FALSE)
                            """,
                            (tid, claim_id_raw, evidence_source_id, quote_excerpt),
                        )
                    await conn.execute(
                        """
                        INSERT INTO open_questions (
                            tenant_id, question_text, status, linked_claim_id
                        ) VALUES (%s, %s, 'OPEN', %s)
                        """,
                        (
                            tid,
                            f"Resolve contradiction involving claim: {str(statement)[:200]}",
                            claim_id_raw,
                        ),
                    )
                    await recompute_epistemic_status_conn(conn, older_id)
                    await recompute_epistemic_status_conn(conn, claim_id_raw)
                    contradictions += 1

                elif verdict.conflict_classification == "DIFFERENT_CONDITIONS":
                    await conn.execute(
                        """
                        INSERT INTO claim_contradictions (
                            tenant_id, claim_a_id, claim_b_id, classification, condition_note
                        ) VALUES (%s, %s, %s, 'DIFFERENT_CONDITIONS', %s)
                        ON CONFLICT (claim_a_id, claim_b_id) DO NOTHING
                        """,
                        (tid, a_id, b_id, verdict.condition_note),
                    )
                    if evidence_source_id is not None and quote_excerpt is not None:
                        await conn.execute(
                            """
                            INSERT INTO claim_evidence (
                                tenant_id, claim_id, source_id, quote_excerpt,
                                quote_verified, stance, modality, coi_flag
                            ) VALUES (%s, %s, %s, %s, TRUE, 'QUALIFIES', 'TEXT', FALSE)
                            """,
                            (tid, older_id, evidence_source_id, quote_excerpt),
                        )

                elif verdict.conflict_classification == "SUPERSEDES_TEMPORALLY":
                    async with conn.cursor() as cur:
                        await supersede_claim(
                            cur,
                            tid,
                            older_id,
                            {
                                "statement": str(statement),
                                "subject_entity_id": subject_entity_id,
                                "predicate": str(predicate),
                                "claim_type": str(claim_type),
                                "extracted_by_family": str(extracted_family),
                            },
                        )
                    superseded += 1

    return {
        "audited": audited,
        "contradictions": contradictions,
        "superseded": superseded,
        "downgraded": downgraded,
        "models_used": sorted(models_used),
    }
