"""Additive M1/M2 schema columns, constraints, and status enums.

Revision ID: 0002_m1_m2_schema
Revises: 0001_initial_schema
Create Date: 2027-01-01 01:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002_m1_m2_schema"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        -- research_runs: M1 control-plane budgets & idempotency
        ALTER TABLE research_runs
            ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT 'DEEP_RESEARCH',
            ADD COLUMN IF NOT EXISTS priority INT NOT NULL DEFAULT 50,
            ADD COLUMN IF NOT EXISTS max_tasks INT NOT NULL DEFAULT 25
                CHECK (max_tasks >= 1),
            ADD COLUMN IF NOT EXISTS max_depth INT NOT NULL DEFAULT 3
                CHECK (max_depth BETWEEN 0 AND 3),
            ADD COLUMN IF NOT EXISTS max_replan INT NOT NULL DEFAULT 2
                CHECK (max_replan >= 0),
            ADD COLUMN IF NOT EXISTS replan_count INT NOT NULL DEFAULT 0
                CHECK (replan_count >= 0),
            ADD COLUMN IF NOT EXISTS token_budget INT NOT NULL DEFAULT 75000
                CHECK (token_budget >= 0),
            ADD COLUMN IF NOT EXISTS cancel_requested BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS idempotency_key TEXT;

        CREATE UNIQUE INDEX IF NOT EXISTS uq_research_runs_tenant_idem
            ON research_runs (tenant_id, idempotency_key)
            WHERE idempotency_key IS NOT NULL;

        ALTER TABLE research_runs DROP CONSTRAINT IF EXISTS research_runs_status_check;
        ALTER TABLE research_runs ADD CONSTRAINT research_runs_status_check
            CHECK (status IN (
                'PENDING', 'RUNNING', 'COMPLETED', 'PARTIAL', 'FAILED', 'CANCELLED'
            ));

        -- dag_tasks: M1 lease, scheduling, idempotency, artifact link
        ALTER TABLE dag_tasks
            ADD COLUMN IF NOT EXISTS priority INT NOT NULL DEFAULT 50,
            ADD COLUMN IF NOT EXISTS not_before TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            ADD COLUMN IF NOT EXISTS idempotency_key TEXT,
            ADD COLUMN IF NOT EXISTS output_artifact_id UUID,
            ADD COLUMN IF NOT EXISTS error_detail TEXT,
            ADD COLUMN IF NOT EXISTS gap_metadata JSONB NOT NULL DEFAULT '{}'::jsonb;

        CREATE UNIQUE INDEX IF NOT EXISTS uq_dag_tasks_run_idem
            ON dag_tasks (run_id, idempotency_key)
            WHERE idempotency_key IS NOT NULL;

        ALTER TABLE dag_tasks DROP CONSTRAINT IF EXISTS dag_tasks_status_check;
        ALTER TABLE dag_tasks ADD CONSTRAINT dag_tasks_status_check
            CHECK (status IN (
                'PENDING', 'READY', 'BLOCKED', 'RUNNING', 'WAITING',
                'WAITING_QUOTA', 'RETRY_SCHEDULED', 'COMPLETED', 'PARTIAL',
                'FAILED', 'DEAD_LETTER', 'CANCELLED'
            ));

        DROP INDEX IF EXISTS idx_dag_tasks_poll;
        CREATE INDEX idx_dag_tasks_poll
            ON dag_tasks (status, not_before, priority, created_at)
            WHERE status IN ('PENDING', 'RETRY_SCHEDULED', 'WAITING_QUOTA');

        -- dag_edges: partial-dependency tolerance
        ALTER TABLE dag_edges
            ADD COLUMN IF NOT EXISTS allow_partial BOOLEAN NOT NULL DEFAULT FALSE;

        -- artifacts: task ownership + uniqueness
        ALTER TABLE artifacts
            ADD COLUMN IF NOT EXISTS task_id UUID REFERENCES dag_tasks(id) ON DELETE SET NULL,
            ADD COLUMN IF NOT EXISTS content_json JSONB;

        CREATE UNIQUE INDEX IF NOT EXISTS uq_artifacts_task_type
            ON artifacts (task_id, artifact_type)
            WHERE task_id IS NOT NULL;

        ALTER TABLE dag_tasks DROP CONSTRAINT IF EXISTS fk_dag_tasks_output_artifact;
        ALTER TABLE dag_tasks ADD CONSTRAINT fk_dag_tasks_output_artifact
            FOREIGN KEY (output_artifact_id) REFERENCES artifacts(id) ON DELETE SET NULL;

        -- provider_buckets: breaker & AIMD state
        ALTER TABLE provider_buckets
            ADD COLUMN IF NOT EXISTS consec_failures INT NOT NULL DEFAULT 0
                CHECK (consec_failures >= 0),
            ADD COLUMN IF NOT EXISTS open_trip_count INT NOT NULL DEFAULT 0
                CHECK (open_trip_count >= 0),
            ADD COLUMN IF NOT EXISTS aimd_clean_calls INT NOT NULL DEFAULT 0
                CHECK (aimd_clean_calls >= 0),
            ADD COLUMN IF NOT EXISTS max_concurrency_ceiling INT NOT NULL DEFAULT 2
                CHECK (max_concurrency_ceiling >= 1);

        -- inference_ledger: cache hit tracking
        ALTER TABLE inference_ledger
            ADD COLUMN IF NOT EXISTS cache_hit BOOLEAN NOT NULL DEFAULT FALSE;

        -- sources: dedup, authority, conditional fetch
        ALTER TABLE sources
            ADD COLUMN IF NOT EXISTS root_domain TEXT,
            ADD COLUMN IF NOT EXISTS origin_org TEXT,
            ADD COLUMN IF NOT EXISTS authority_tier INT NOT NULL DEFAULT 3,
            ADD COLUMN IF NOT EXISTS is_canonical_rep BOOLEAN NOT NULL DEFAULT TRUE,
            ADD COLUMN IF NOT EXISTS etag TEXT,
            ADD COLUMN IF NOT EXISTS last_modified TEXT,
            ADD COLUMN IF NOT EXISTS outbound_primary_ids TEXT[] NOT NULL DEFAULT '{}';

        -- source_chunks: section path
        ALTER TABLE source_chunks
            ADD COLUMN IF NOT EXISTS section_path TEXT NOT NULL DEFAULT '';

        -- claims: Layer 6 Truth Firewall fields & epistemic enum expansion
        ALTER TABLE claims
            ADD COLUMN IF NOT EXISTS indep_cluster_count INT NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS contradiction_count INT NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS is_inference BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS coi_flag BOOLEAN NOT NULL DEFAULT FALSE;

        ALTER TABLE claims DROP CONSTRAINT IF EXISTS claims_epistemic_status_check;
        ALTER TABLE claims ADD CONSTRAINT claims_epistemic_status_check
            CHECK (epistemic_status IN (
                'UNVERIFIED', 'SUPPORTED', 'CORROBORATED', 'CONTESTED',
                'REFUTED', 'SUPERSEDED',
                'SOURCE_ATTRIBUTED', 'INDEPENDENTLY_CORROBORATED', 'DISPUTED',
                'REPRODUCED_EMPIRICALLY', 'OBSERVED_FACT', 'MODEL_INFERENCE'
            ));

        -- claim_evidence: modality, coi_flag, expanded stance
        ALTER TABLE claim_evidence
            ADD COLUMN IF NOT EXISTS modality TEXT NOT NULL DEFAULT 'TEXT',
            ADD COLUMN IF NOT EXISTS coi_flag BOOLEAN NOT NULL DEFAULT FALSE;

        ALTER TABLE claim_evidence DROP CONSTRAINT IF EXISTS claim_evidence_stance_check;
        ALTER TABLE claim_evidence ADD CONSTRAINT claim_evidence_stance_check
            CHECK (stance IN (
                'SUPPORTS', 'CONTRADICTS', 'REPRODUCES', 'REFUTES', 'CONTEXT'
            ));
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE claim_evidence DROP CONSTRAINT IF EXISTS claim_evidence_stance_check;
        ALTER TABLE claim_evidence
            DROP COLUMN IF EXISTS modality,
            DROP COLUMN IF EXISTS coi_flag;

        ALTER TABLE claims DROP CONSTRAINT IF EXISTS claims_epistemic_status_check;
        ALTER TABLE claims
            DROP COLUMN IF EXISTS indep_cluster_count,
            DROP COLUMN IF EXISTS contradiction_count,
            DROP COLUMN IF EXISTS is_inference,
            DROP COLUMN IF EXISTS coi_flag;

        ALTER TABLE source_chunks DROP COLUMN IF EXISTS section_path;

        ALTER TABLE sources
            DROP COLUMN IF EXISTS root_domain,
            DROP COLUMN IF EXISTS origin_org,
            DROP COLUMN IF EXISTS authority_tier,
            DROP COLUMN IF EXISTS is_canonical_rep,
            DROP COLUMN IF EXISTS etag,
            DROP COLUMN IF EXISTS last_modified,
            DROP COLUMN IF EXISTS outbound_primary_ids;

        ALTER TABLE inference_ledger DROP COLUMN IF EXISTS cache_hit;

        ALTER TABLE provider_buckets
            DROP COLUMN IF EXISTS consec_failures,
            DROP COLUMN IF EXISTS open_trip_count,
            DROP COLUMN IF EXISTS aimd_clean_calls,
            DROP COLUMN IF NOT EXISTS max_concurrency_ceiling;

        ALTER TABLE dag_tasks DROP CONSTRAINT IF EXISTS fk_dag_tasks_output_artifact;
        DROP INDEX IF EXISTS uq_artifacts_task_type;
        ALTER TABLE artifacts
            DROP COLUMN IF EXISTS task_id,
            DROP COLUMN IF EXISTS content_json;

        ALTER TABLE dag_edges DROP COLUMN IF EXISTS allow_partial;

        DROP INDEX IF EXISTS uq_dag_tasks_run_idem;
        ALTER TABLE dag_tasks
            DROP COLUMN IF EXISTS priority,
            DROP COLUMN IF EXISTS not_before,
            DROP COLUMN IF EXISTS idempotency_key,
            DROP COLUMN IF EXISTS output_artifact_id,
            DROP COLUMN IF EXISTS error_detail,
            DROP COLUMN IF EXISTS gap_metadata;

        DROP INDEX IF EXISTS uq_research_runs_tenant_idem;
        ALTER TABLE research_runs
            DROP COLUMN IF EXISTS mode,
            DROP COLUMN IF EXISTS priority,
            DROP COLUMN IF EXISTS max_tasks,
            DROP COLUMN IF EXISTS max_depth,
            DROP COLUMN IF EXISTS max_replan,
            DROP COLUMN IF EXISTS replan_count,
            DROP COLUMN IF EXISTS token_budget,
            DROP COLUMN IF EXISTS cancel_requested,
            DROP COLUMN IF EXISTS idempotency_key;
        """
    )
