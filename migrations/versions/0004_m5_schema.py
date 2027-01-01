"""Additive M5 schema columns for 4-channel trend_signals and air-gapped experiments.

Revision ID: 0004_m5_schema
Revises: 0003_m3_m4_schema
Create Date: 2027-01-01 03:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004_m5_schema"
down_revision: str | Sequence[str] | None = "0003_m3_m4_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE trend_signals
            ADD COLUMN IF NOT EXISTS entity_id UUID REFERENCES entities(id) ON DELETE SET NULL,
            ADD COLUMN IF NOT EXISTS attention_score NUMERIC(10,4) NOT NULL DEFAULT 0.0,
            ADD COLUMN IF NOT EXISTS research_score NUMERIC(10,4) NOT NULL DEFAULT 0.0,
            ADD COLUMN IF NOT EXISTS dev_adoption_score NUMERIC(10,4) NOT NULL DEFAULT 0.0,
            ADD COLUMN IF NOT EXISTS prod_adoption_score NUMERIC(10,4) NOT NULL DEFAULT 0.0,
            ADD COLUMN IF NOT EXISTS entropy_bits NUMERIC(8,4) NOT NULL DEFAULT 0.0,
            ADD COLUMN IF NOT EXISTS hype_dominated BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS insufficient_baseline BOOLEAN NOT NULL DEFAULT TRUE,
            ADD COLUMN IF NOT EXISTS cusum_alert BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS cusum_stat NUMERIC(10,4) NOT NULL DEFAULT 0.0,
            ADD COLUMN IF NOT EXISTS breakdown_json JSONB NOT NULL DEFAULT '{}'::jsonb;

        CREATE INDEX IF NOT EXISTS idx_trend_signals_tenant_topic
            ON trend_signals (tenant_id, topic_key, window_end DESC);

        ALTER TABLE experiments
            ADD COLUMN IF NOT EXISTS template_name TEXT,
            ADD COLUMN IF NOT EXISTS code_sha256 TEXT,
            ADD COLUMN IF NOT EXISTS dataset_sha256 TEXT,
            ADD COLUMN IF NOT EXISTS seed INT NOT NULL DEFAULT 42,
            ADD COLUMN IF NOT EXISTS chart_spec JSONB,
            ADD COLUMN IF NOT EXISTS backend TEXT NOT NULL DEFAULT 'subprocess',
            ADD COLUMN IF NOT EXISTS error_detail TEXT;

        ALTER TABLE experiments DROP CONSTRAINT IF EXISTS experiments_status_check;
        ALTER TABLE experiments ADD CONSTRAINT experiments_status_check
            CHECK (status IN (
                'DRAFT', 'RUNNING', 'COMPLETED', 'FAILED', 'TIMEOUT', 'CANCELLED'
            ));
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE experiments DROP CONSTRAINT IF EXISTS experiments_status_check;
        ALTER TABLE experiments
            DROP COLUMN IF EXISTS template_name,
            DROP COLUMN IF EXISTS code_sha256,
            DROP COLUMN IF EXISTS dataset_sha256,
            DROP COLUMN IF EXISTS seed,
            DROP COLUMN IF EXISTS chart_spec,
            DROP COLUMN IF EXISTS backend,
            DROP COLUMN IF EXISTS error_detail;

        DROP INDEX IF EXISTS idx_trend_signals_tenant_topic;
        ALTER TABLE trend_signals
            DROP COLUMN IF EXISTS entity_id,
            DROP COLUMN IF EXISTS attention_score,
            DROP COLUMN IF EXISTS research_score,
            DROP COLUMN IF EXISTS dev_adoption_score,
            DROP COLUMN IF EXISTS prod_adoption_score,
            DROP COLUMN IF EXISTS entropy_bits,
            DROP COLUMN IF EXISTS hype_dominated,
            DROP COLUMN IF EXISTS insufficient_baseline,
            DROP COLUMN IF EXISTS cusum_alert,
            DROP COLUMN IF EXISTS cusum_stat,
            DROP COLUMN IF EXISTS breakdown_json;
        """
    )
