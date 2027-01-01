"""Bi-temporal knowledge graph, entity resolution, supersession, and bounded traversal."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.db.session import tenant_transaction
from nexus.retrieval.embedder import format_pgvector

Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def _follow_merge_chain(cursor: Any, entity_id: UUID) -> UUID:
    current = entity_id
    seen: set[UUID] = {current}
    for _ in range(10):
        await cursor.execute(
            "SELECT merged_into_id FROM entities WHERE id = %s",
            (current,),
        )
        row = await cursor.fetchone()
        if row is None or row[0] is None:
            return current
        nxt = UUID(str(row[0]))
        if nxt in seen:
            return current
        seen.add(nxt)
        current = nxt
    return current


async def resolve_or_create_entity(
    cursor: Any,
    tenant_id: UUID | str,
    entity_type: str,
    name: str,
    *,
    external_key: str | None = None,
    embedding: list[float] | None = None,
) -> UUID:
    """Resolve an entity via exact external_key, normalized name, trigram/vector, or insert."""
    tid = UUID(str(tenant_id))
    clean_name = " ".join(name.strip().split())

    # 1) Exact external_key match.
    if external_key:
        await cursor.execute(
            """
            SELECT id FROM entities
            WHERE tenant_id = %s AND external_key = %s
            LIMIT 1
            """,
            (tid, external_key.strip()),
        )
        row = await cursor.fetchone()
        if row is not None:
            return await _follow_merge_chain(cursor, UUID(str(row[0])))

    # 2) Case-insensitive normalized match on canonical_name.
    await cursor.execute(
        """
        SELECT id FROM entities
        WHERE tenant_id = %s AND entity_type = %s AND lower(canonical_name) = lower(%s)
        LIMIT 1
        """,
        (tid, entity_type, clean_name),
    )
    row = await cursor.fetchone()
    if row is not None:
        return await _follow_merge_chain(cursor, UUID(str(row[0])))

    # 3) pg_trgm similarity > 0.65 scoped by entity_type.
    await cursor.execute(
        """
        SELECT id, similarity(canonical_name, %s) AS sim
        FROM entities
        WHERE tenant_id = %s AND entity_type = %s
          AND similarity(canonical_name, %s) > 0.65
        ORDER BY sim DESC
        LIMIT 1
        """,
        (clean_name, tid, entity_type, clean_name),
    )
    row = await cursor.fetchone()
    if row is not None:
        return await _follow_merge_chain(cursor, UUID(str(row[0])))

    # 3b) Vector cosine similarity > 0.88 scoped by entity_type.
    vec_lit = format_pgvector(embedding) if embedding is not None else None
    if vec_lit is not None:
        await cursor.execute(
            """
            SELECT id, (1.0 - (embedding <=> %s::halfvec(384))) AS cos_sim
            FROM entities
            WHERE tenant_id = %s AND entity_type = %s
              AND embedding IS NOT NULL
              AND (1.0 - (embedding <=> %s::halfvec(384))) > 0.88
            ORDER BY cos_sim DESC
            LIMIT 1
            """,
            (vec_lit, tid, entity_type, vec_lit),
        )
        row = await cursor.fetchone()
        if row is not None:
            return await _follow_merge_chain(cursor, UUID(str(row[0])))

    # 4) Insert new entity.
    if vec_lit is not None:
        await cursor.execute(
            """
            INSERT INTO entities (tenant_id, canonical_name, entity_type, external_key, embedding)
            VALUES (%s, %s, %s, %s, %s::halfvec(384))
            RETURNING id
            """,
            (tid, clean_name, entity_type, external_key, vec_lit),
        )
    else:
        await cursor.execute(
            """
            INSERT INTO entities (tenant_id, canonical_name, entity_type, external_key)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (tid, clean_name, entity_type, external_key),
        )
    inserted = await cursor.fetchone()
    assert inserted is not None
    return UUID(str(inserted[0]))


async def merge_entities_reversible(
    pool: Pool,
    tenant_id: UUID | str,
    source_entity_id: UUID | str,
    target_entity_id: UUID | str,
) -> bool:
    """Reversibly merge source_entity_id into target_entity_id via merged_into_id."""
    tid = UUID(str(tenant_id))
    src = UUID(str(source_entity_id))
    dst = UUID(str(target_entity_id))
    if src == dst:
        raise ValueError("Cannot merge entity into itself.")

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            UPDATE entities
            SET merged_into_id = %s
            WHERE id = %s AND tenant_id = %s
            """,
            (dst, src, tid),
        )
        return (cur.rowcount or 0) > 0


async def supersede_claim(
    cursor: Any,
    tenant_id: UUID | str,
    old_claim_id: UUID | str,
    new_claim_data: dict[str, Any],
) -> UUID:
    """Close old claim bi-temporally and insert a linked replacement version."""
    tid = UUID(str(tenant_id))
    old_id = UUID(str(old_claim_id))

    await cursor.execute(
        """
        SELECT claim_group_id, subject_entity_id, predicate, claim_type,
               extracted_by_family, valid_from
        FROM claims
        WHERE id = %s AND tenant_id = %s
        FOR UPDATE
        """,
        (old_id, tid),
    )
    row = await cursor.fetchone()
    if row is None:
        raise ValueError(f"Claim '{old_id}' not found.")

    group_id = UUID(str(row[0])) if row[0] is not None else old_id
    subject_id = new_claim_data.get("subject_entity_id", row[1])
    predicate = str(new_claim_data.get("predicate", row[2] or "states"))
    claim_type = str(new_claim_data.get("claim_type", row[3] or "FACTUAL"))
    extracted_by = str(new_claim_data.get("extracted_by_family", row[4]))
    statement = str(new_claim_data["statement"])
    epistemic_status = str(new_claim_data.get("epistemic_status", "SOURCE_ATTRIBUTED"))
    object_text = new_claim_data.get("object_text")

    # Close old claim without overwriting historical statement.
    await cursor.execute(
        """
        UPDATE claims
        SET valid_to = GREATEST(clock_timestamp(), valid_from + interval '1 millisecond'),
            superseded_at = clock_timestamp(),
            epistemic_status = 'SUPERSEDED'
        WHERE id = %s
        """,
        (old_id,),
    )

    await cursor.execute(
        """
        INSERT INTO claims (
            tenant_id, subject_entity_id, statement, claim_type, predicate,
            object_text, epistemic_status, extracted_by_family,
            supersedes_claim_id, claim_group_id, valid_from, recorded_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp(), clock_timestamp())
        RETURNING id
        """,
        (
            tid,
            subject_id,
            statement,
            claim_type,
            predicate,
            object_text,
            epistemic_status,
            extracted_by,
            old_id,
            group_id,
        ),
    )
    inserted = await cursor.fetchone()
    assert inserted is not None
    return UUID(str(inserted[0]))


async def query_claims_as_of(
    pool: Pool,
    tenant_id: UUID | str,
    as_of_ts: datetime,
    *,
    subject_entity_id: UUID | str | None = None,
    epistemic_status: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return claims recorded and not yet superseded as of historical timestamp."""
    tid = UUID(str(tenant_id))
    clauses = [
        "recorded_at <= %s",
        "(superseded_at IS NULL OR superseded_at > %s)",
    ]
    params: list[Any] = [as_of_ts, as_of_ts]

    if subject_entity_id is not None:
        clauses.append("subject_entity_id = %s")
        params.append(UUID(str(subject_entity_id)))
    if epistemic_status:
        clauses.append("epistemic_status = %s")
        params.append(epistemic_status)
    params.append(limit)

    where_sql = " AND ".join(clauses)
    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            f"""
            SELECT id, statement, subject_entity_id, predicate, epistemic_status,
                   extracted_by_family, audited_by_family, indep_cluster_count,
                   contradiction_count, coi_flag, valid_from, valid_to,
                   recorded_at, superseded_at, supersedes_claim_id, claim_group_id
            FROM claims
            WHERE {where_sql}
            ORDER BY recorded_at DESC
            LIMIT %s
            """,
            tuple(params),
        )
        rows = await cur.fetchall()
        return [
            {
                "id": str(r[0]),
                "statement": str(r[1]),
                "subject_entity_id": str(r[2]) if r[2] else None,
                "predicate": str(r[3]),
                "epistemic_status": str(r[4]),
                "extracted_by_family": str(r[5]),
                "audited_by_family": str(r[6]) if r[6] else None,
                "indep_cluster_count": int(r[7]),
                "contradiction_count": int(r[8]),
                "coi_flag": bool(r[9]),
                "valid_from": r[10].isoformat() if r[10] else None,
                "valid_to": r[11].isoformat() if r[11] else None,
                "recorded_at": r[12].isoformat() if r[12] else None,
                "superseded_at": r[13].isoformat() if r[13] else None,
                "supersedes_claim_id": str(r[14]) if r[14] else None,
                "claim_group_id": str(r[15]) if r[15] else None,
            }
            for r in rows
        ]


async def diff_claims_between(
    pool: Pool,
    tenant_id: UUID | str,
    since_ts: datetime,
    until_ts: datetime,
) -> dict[str, list[dict[str, Any]]]:
    """Return added, superseded, and newly_disputed claims within [since_ts, until_ts]."""
    tid = UUID(str(tenant_id))
    async with tenant_transaction(pool, tid) as conn:
        added_cur = await conn.execute(
            """
            SELECT c.id, c.statement, c.epistemic_status, c.recorded_at,
                   COALESCE(array_agg(DISTINCT ce.source_id::text)
                            FILTER (WHERE ce.source_id IS NOT NULL), '{}') AS source_ids
            FROM claims c
            LEFT JOIN claim_evidence ce ON ce.claim_id = c.id
            WHERE c.recorded_at >= %s AND c.recorded_at <= %s
            GROUP BY c.id
            ORDER BY c.recorded_at DESC
            """,
            (since_ts, until_ts),
        )
        added = [
            {
                "id": str(r[0]),
                "statement": str(r[1]),
                "epistemic_status": str(r[2]),
                "recorded_at": r[3].isoformat() if r[3] else None,
                "source_ids": list(r[4] or []),
            }
            for r in await added_cur.fetchall()
        ]

        sup_cur = await conn.execute(
            """
            SELECT c.id, c.statement, c.superseded_at,
                   COALESCE(array_agg(DISTINCT ce.source_id::text)
                            FILTER (WHERE ce.source_id IS NOT NULL), '{}') AS source_ids
            FROM claims c
            LEFT JOIN claim_evidence ce ON ce.claim_id = c.id
            WHERE c.superseded_at IS NOT NULL
              AND c.superseded_at >= %s AND c.superseded_at <= %s
            GROUP BY c.id
            ORDER BY c.superseded_at DESC
            """,
            (since_ts, until_ts),
        )
        superseded = [
            {
                "id": str(r[0]),
                "statement": str(r[1]),
                "superseded_at": r[2].isoformat() if r[2] else None,
                "source_ids": list(r[3] or []),
            }
            for r in await sup_cur.fetchall()
        ]

        disp_cur = await conn.execute(
            """
            SELECT c.id, c.statement, c.contradiction_count, cc.classification, cc.created_at,
                   COALESCE(array_agg(DISTINCT ce.source_id::text)
                            FILTER (WHERE ce.source_id IS NOT NULL), '{}') AS source_ids
            FROM claim_contradictions cc
            JOIN claims c ON c.id IN (cc.claim_a_id, cc.claim_b_id)
            LEFT JOIN claim_evidence ce ON ce.claim_id = c.id
            WHERE cc.created_at >= %s AND cc.created_at <= %s
              AND cc.classification = 'TRUE_CONTRADICTION'
            GROUP BY c.id, cc.classification, cc.created_at
            ORDER BY cc.created_at DESC
            """,
            (since_ts, until_ts),
        )
        newly_disputed = [
            {
                "id": str(r[0]),
                "statement": str(r[1]),
                "contradiction_count": int(r[2]),
                "classification": str(r[3]),
                "created_at": r[4].isoformat() if r[4] else None,
                "source_ids": list(r[5] or []),
            }
            for r in await disp_cur.fetchall()
        ]

    return {
        "added": added,
        "superseded": superseded,
        "newly_disputed": newly_disputed,
    }


async def query_graph_neighbors(
    pool: Pool,
    tenant_id: UUID | str,
    entity_id: UUID | str,
    *,
    max_depth: int = 2,
    max_edges: int = 150,
) -> dict[str, Any]:
    """Bounded cycle-safe recursive CTE traversal over active entity_relations."""
    tid = UUID(str(tenant_id))
    root_id = UUID(str(entity_id))
    depth = max(1, min(4, int(max_depth)))
    edge_cap = max(1, min(500, int(max_edges)))

    async with tenant_transaction(pool, tid) as conn:
        ecur = await conn.execute(
            """
            WITH RECURSIVE walk AS (
                SELECT
                    r.id,
                    r.subject_entity_id AS src_id,
                    r.object_entity_id AS dst_id,
                    COALESCE(r.rel_type, r.predicate) AS rel_type,
                    r.claim_id,
                    1 AS depth,
                    ARRAY[%s::uuid, r.object_entity_id] AS path
                FROM entity_relations r
                WHERE r.subject_entity_id = %s
                  AND r.valid_to IS NULL

                UNION ALL

                SELECT
                    r.id,
                    r.subject_entity_id AS src_id,
                    r.object_entity_id AS dst_id,
                    COALESCE(r.rel_type, r.predicate) AS rel_type,
                    r.claim_id,
                    w.depth + 1 AS depth,
                    w.path || r.object_entity_id
                FROM walk w
                JOIN entity_relations r ON r.subject_entity_id = w.dst_id
                WHERE w.depth < %s
                  AND r.valid_to IS NULL
                  AND NOT (r.object_entity_id = ANY(w.path))
            )
            SELECT DISTINCT id, src_id, dst_id, rel_type, claim_id, depth
            FROM walk
            ORDER BY depth ASC
            LIMIT %s
            """,
            (root_id, root_id, depth, edge_cap),
        )
        edge_rows = await ecur.fetchall()

        node_ids: set[UUID] = {root_id}
        edges: list[dict[str, Any]] = []
        for r in edge_rows:
            src_u = UUID(str(r[1]))
            dst_u = UUID(str(r[2]))
            node_ids.add(src_u)
            node_ids.add(dst_u)
            edges.append(
                {
                    "id": str(r[0]),
                    "source": str(src_u),
                    "target": str(dst_u),
                    "rel_type": str(r[3]),
                    "claim_id": str(r[4]) if r[4] else None,
                    "depth": int(r[5]),
                }
            )

        ncur = await conn.execute(
            """
            SELECT id, canonical_name, entity_type, external_key, merged_into_id
            FROM entities
            WHERE id = ANY(%s::uuid[])
            """,
            (list(node_ids),),
        )
        nodes = [
            {
                "id": str(r[0]),
                "name": str(r[1]),
                "entity_type": str(r[2]),
                "external_key": str(r[3]) if r[3] else None,
                "merged_into_id": str(r[4]) if r[4] else None,
            }
            for r in await ncur.fetchall()
        ]

    return {"nodes": nodes, "edges": edges, "root_entity_id": str(root_id), "max_depth": depth}
