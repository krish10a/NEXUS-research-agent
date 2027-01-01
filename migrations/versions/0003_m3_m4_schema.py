"""Additive M3/M4/API schema columns for bi-temporal memory, multimodal audit, and event seq.

Revision ID: 0003_m3_m4_schema
Revises: 0002_m1_m2_schema
Create Date: 2027-01-01 02:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003_m3_m4_schema"
down_revision: str | Sequence[str] | None = "0002_m1_m2_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        -- entities: external_key + optional 384-d embedding for vector resolution
        ALTER TABLE entities
            ADD COLUMN IF NOT EXISTS external_key TEXT,
            ADD COLUMN IF NOT EXISTS embedding halfvec(384);

        CREATE UNIQUE INDEX IF NOT EXISTS uq_entities_tenant_ext_key
            ON entities (tenant_id, external_key)
            WHERE external_key IS NOT NULL;

        -- claims: bi-temporal supersession chain + triple fields + limitations
        ALTER TABLE claims
            ADD COLUMN IF NOT EXISTS supersedes_claim_id UUID
                REFERENCES claims(id) ON DELETE SET NULL,
            ADD COLUMN IF NOT EXISTS claim_group_id UUID,
            ADD COLUMN IF NOT EXISTS predicate TEXT NOT NULL DEFAULT 'states',
            ADD COLUMN IF NOT EXISTS object_text TEXT,
            ADD COLUMN IF NOT EXISTS limitations TEXT;

        UPDATE claims SET claim_group_id = id WHERE claim_group_id IS NULL;

        CREATE INDEX IF NOT EXISTS idx_claims_group
            ON claims (tenant_id, claim_group_id);
        CREATE INDEX IF NOT EXISTS idx_claims_bitemporal
            ON claims (tenant_id, recorded_at, superseded_at);

        -- claim_contradictions: classification & condition note
        ALTER TABLE claim_contradictions
            ADD COLUMN IF NOT EXISTS classification TEXT NOT NULL DEFAULT 'TRUE_CONTRADICTION'
                CHECK (classification IN (
                    'TRUE_CONTRADICTION',
                    'DIFFERENT_CONDITIONS',
                    'SUPERSEDES_TEMPORALLY'
                )),
            ADD COLUMN IF NOT EXISTS condition_note TEXT;

        -- claim_evidence: allow QUALIFIES stance for DIFFERENT_CONDITIONS
        ALTER TABLE claim_evidence DROP CONSTRAINT IF EXISTS claim_evidence_stance_check;
        ALTER TABLE claim_evidence ADD CONSTRAINT claim_evidence_stance_check
            CHECK (stance IN (
                'SUPPORTS', 'CONTRADICTS', 'REPRODUCES', 'REFUTES', 'CONTEXT', 'QUALIFIES'
            ));

        -- media_processing_audit: honest multimodal coverage flags & segments
        ALTER TABLE media_processing_audit
            ADD COLUMN IF NOT EXISTS audio_analyzed BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS visual_analyzed BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS transcript_available BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS failure_reason TEXT,
            ADD COLUMN IF NOT EXISTS segments_json JSONB NOT NULL DEFAULT '[]'::jsonb;

        ALTER TABLE media_processing_audit
            DROP CONSTRAINT IF EXISTS media_processing_audit_coverage_mode_check;
        ALTER TABLE media_processing_audit
            ADD CONSTRAINT media_processing_audit_coverage_mode_check
            CHECK (coverage_mode IN (
                'FULL_MULTIMODAL',
                'SAMPLED_FRAMES',
                'AUDIO_PLUS_KEYFRAMES',
                'AUDIO_VISUAL_SAMPLED',
                'TRANSCRIPT_ONLY',
                'METADATA_ONLY',
                'UNAVAILABLE'
            ));

        -- entity_relations: rel_type alias & optional metadata
        ALTER TABLE entity_relations
            ADD COLUMN IF NOT EXISTS rel_type TEXT;

        UPDATE entity_relations SET rel_type = predicate WHERE rel_type IS NULL;

        -- execution_events: monotonic seq for ?after_seq= cursor polling
        ALTER TABLE execution_events
            ADD COLUMN IF NOT EXISTS seq BIGSERIAL;

        CREATE INDEX IF NOT EXISTS idx_execution_events_run_seq
            ON execution_events (run_id, seq ASC);

        -- Ensure nexus_app has privileges on the new sequence.
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nexus_app') THEN
                GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO nexus_app;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS idx_execution_events_run_seq;
        ALTER TABLE execution_events DROP COLUMN IF EXISTS seq;

        ALTER TABLE entity_relations DROP COLUMN IF EXISTS rel_type;

        ALTER TABLE media_processing_audit
            DROP COLUMN IF EXISTS audio_analyzed,
            DROP COLUMN IF EXISTS visual_analyzed,
            DROP COLUMN IF EXISTS transcript_available,
            DROP COLUMN IF EXISTS failure_reason,
            DROP COLUMN IF EXISTS segments_json;

        ALTER TABLE claim_contradictions
            DROP COLUMN IF EXISTS classification,
            DROP COLUMN IF EXISTS condition_note;

        DROP INDEX IF EXISTS idx_claims_bitemporal;
        DROP INDEX IF EXISTS idx_claims_group;
        ALTER TABLE claims
            DROP COLUMN IF EXISTS supersedes_claim_id,
            DROP COLUMN IF EXISTS claim_group_id,
            DROP COLUMN IF EXISTS predicate,
            DROP COLUMN IF EXISTS object_text,
            DROP COLUMN IF EXISTS limitations;

        DROP INDEX IF EXISTS uq_entities_tenant_ext_key;
        ALTER TABLE entities
            DROP COLUMN IF EXISTS external_key,
            DROP COLUMN IF EXISTS embedding;
        """
    )
