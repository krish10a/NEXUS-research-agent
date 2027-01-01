"""Initial unified NEXUS v4.0 schema with RLS and atomic quota RPCs.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2027-01-01 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SCOPED_TABLES: tuple[str, ...] = (
    "research_runs",
    "dag_tasks",
    "dag_edges",
    "artifacts",
    "inference_cache",
    "inference_ledger",
    "watchlists",
    "sources",
    "media_processing_audit",
    "source_chunks",
    "entities",
    "claims",
    "claim_evidence",
    "entity_relations",
    "claim_contradictions",
    "open_questions",
    "trend_signals",
    "forecasts",
    "experiments",
    "execution_events",
)


def upgrade() -> None:
    op.execute(
        """
        CREATE EXTENSION IF NOT EXISTS pgcrypto;
        CREATE EXTENSION IF NOT EXISTS vector;
        CREATE EXTENSION IF NOT EXISTS pg_trgm;
        """
    )

    op.execute(
        """
        CREATE TABLE tenants (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            slug            TEXT NOT NULL UNIQUE,
            display_name    TEXT NOT NULL,
            is_active       BOOLEAN NOT NULL DEFAULT TRUE,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );

        CREATE TABLE research_runs (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            query_text      TEXT NOT NULL,
            priority_lane   TEXT NOT NULL CHECK (priority_lane IN (
                                'P0_INTERACTIVE',
                                'P1_SCHEDULED_BRIEF',
                                'P2_OBSERVE_ENRICH',
                                'P3_ANTICIPATE_BG'
                            )),
            status          TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN (
                                'PENDING',
                                'RUNNING',
                                'COMPLETED',
                                'FAILED',
                                'CANCELLED'
                            )),
            budget_tokens   INT NOT NULL DEFAULT 200000 CHECK (budget_tokens >= 0),
            tokens_spent    INT NOT NULL DEFAULT 0 CHECK (tokens_spent >= 0),
            error_message   TEXT,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            completed_at    TIMESTAMPTZ
        );
        CREATE INDEX idx_research_runs_tenant_status
            ON research_runs (tenant_id, status, created_at DESC);

        CREATE TABLE dag_tasks (
            id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id           UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            run_id              UUID NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
            task_key            TEXT NOT NULL,
            task_class          TEXT NOT NULL,
            priority_lane       TEXT NOT NULL CHECK (priority_lane IN (
                                    'P0_INTERACTIVE',
                                    'P1_SCHEDULED_BRIEF',
                                    'P2_OBSERVE_ENRICH',
                                    'P3_ANTICIPATE_BG'
                                )),
            dag_depth           INT NOT NULL DEFAULT 0 CHECK (dag_depth BETWEEN 0 AND 3),
            status              TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN (
                                    'PENDING',
                                    'READY',
                                    'RUNNING',
                                    'WAITING',
                                    'COMPLETED',
                                    'FAILED',
                                    'CANCELLED'
                                )),
            payload             JSONB NOT NULL DEFAULT '{}'::jsonb,
            result_artifact_id  UUID,
            attempt_count       INT NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
            max_attempts        INT NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
            fencing_token       BIGINT NOT NULL DEFAULT 0 CHECK (fencing_token >= 0),
            worker_id           TEXT,
            lease_expires_at    TIMESTAMPTZ,
            wait_reason         TEXT,
            next_eligible_at    TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            created_at          TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            updated_at          TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (run_id, task_key)
        );
        CREATE INDEX idx_dag_tasks_poll
            ON dag_tasks (status, next_eligible_at, priority_lane)
            WHERE status IN ('READY', 'WAITING');
        CREATE INDEX idx_dag_tasks_run
            ON dag_tasks (tenant_id, run_id, dag_depth);

        CREATE TABLE dag_edges (
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            run_id          UUID NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
            from_task_id    UUID NOT NULL REFERENCES dag_tasks(id) ON DELETE CASCADE,
            to_task_id      UUID NOT NULL REFERENCES dag_tasks(id) ON DELETE CASCADE,
            edge_kind       TEXT NOT NULL DEFAULT 'DEPENDS_ON' CHECK (edge_kind IN (
                                'DEPENDS_ON',
                                'FOLLOW_UP'
                            )),
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (from_task_id, to_task_id),
            CHECK (from_task_id <> to_task_id)
        );

        CREATE TABLE artifacts (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            run_id          UUID REFERENCES research_runs(id) ON DELETE SET NULL,
            artifact_type   TEXT NOT NULL,
            content_hash    TEXT NOT NULL,
            mime_type       TEXT NOT NULL DEFAULT 'application/json',
            storage_uri     TEXT,
            payload         JSONB,
            byte_size       INT NOT NULL DEFAULT 0 CHECK (byte_size >= 0),
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (tenant_id, content_hash)
        );

        ALTER TABLE dag_tasks
            ADD CONSTRAINT fk_dag_tasks_result_artifact
            FOREIGN KEY (result_artifact_id) REFERENCES artifacts(id) ON DELETE SET NULL;

        CREATE TABLE provider_buckets (
            provider_key        TEXT PRIMARY KEY,
            model_family        TEXT NOT NULL,
            model_slug          TEXT NOT NULL,
            rpm_limit           INT NOT NULL CHECK (rpm_limit > 0),
            rpm_max_aimd        INT CHECK (rpm_max_aimd IS NULL OR rpm_max_aimd >= rpm_limit),
            rpm_burst           INT NOT NULL DEFAULT 1 CHECK (rpm_burst >= 1),
            rpm_tokens_avail    NUMERIC(12,4) NOT NULL DEFAULT 1 CHECK (rpm_tokens_avail >= 0),
            tpm_limit           INT NOT NULL CHECK (tpm_limit > 0),
            tpm_tokens_avail    NUMERIC(14,4) NOT NULL DEFAULT 0 CHECK (tpm_tokens_avail >= 0),
            rpd_limit           INT NOT NULL DEFAULT 0 CHECK (rpd_limit >= 0),
            rpd_used            INT NOT NULL DEFAULT 0 CHECK (rpd_used >= 0),
            retry_calls_used    INT NOT NULL DEFAULT 0 CHECK (retry_calls_used >= 0),
            rpd_reset_at        TIMESTAMPTZ NOT NULL DEFAULT (
                                    date_trunc('day', clock_timestamp()) + interval '1 day'
                                ),
            media_sec_limit     INT NOT NULL DEFAULT 0 CHECK (media_sec_limit >= 0),
            media_sec_used      INT NOT NULL DEFAULT 0 CHECK (media_sec_used >= 0),
            inflight_count      INT NOT NULL DEFAULT 0 CHECK (inflight_count >= 0),
            max_concurrency     INT NOT NULL DEFAULT 1 CHECK (max_concurrency >= 1),
            circuit_state       TEXT NOT NULL DEFAULT 'CLOSED' CHECK (circuit_state IN (
                                    'CLOSED',
                                    'HALF_OPEN',
                                    'OPEN',
                                    'DISABLED_AUTH'
                                )),
            is_disabled         BOOLEAN NOT NULL DEFAULT FALSE,
            cooldown_until      TIMESTAMPTZ,
            last_refill_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            updated_at          TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );

        CREATE TABLE inference_cache (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            cache_key       TEXT NOT NULL,
            provider_key    TEXT NOT NULL,
            model_family    TEXT NOT NULL,
            status          TEXT NOT NULL DEFAULT 'INFLIGHT' CHECK (status IN (
                                'INFLIGHT',
                                'READY'
                            )),
            response_json   JSONB,
            tokens_used     INT NOT NULL DEFAULT 0 CHECK (tokens_used >= 0),
            expires_at      TIMESTAMPTZ,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (tenant_id, cache_key)
        );

        CREATE TABLE inference_ledger (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            run_id          UUID REFERENCES research_runs(id) ON DELETE SET NULL,
            task_id         UUID REFERENCES dag_tasks(id) ON DELETE SET NULL,
            provider_key    TEXT NOT NULL REFERENCES provider_buckets(provider_key),
            model_family    TEXT NOT NULL,
            priority_lane   TEXT NOT NULL CHECK (priority_lane IN (
                                'P0_INTERACTIVE',
                                'P1_SCHEDULED_BRIEF',
                                'P2_OBSERVE_ENRICH',
                                'P3_ANTICIPATE_BG'
                            )),
            is_retry        BOOLEAN NOT NULL DEFAULT FALSE,
            prompt_tokens   INT NOT NULL DEFAULT 0 CHECK (prompt_tokens >= 0),
            completion_tok  INT NOT NULL DEFAULT 0 CHECK (completion_tok >= 0),
            media_sec       INT NOT NULL DEFAULT 0 CHECK (media_sec >= 0),
            latency_ms      INT NOT NULL DEFAULT 0 CHECK (latency_ms >= 0),
            outcome         TEXT NOT NULL CHECK (outcome IN (
                                'OK',
                                'CACHE_HIT',
                                'RATE_LIMITED',
                                'TIMEOUT',
                                'ERROR',
                                'SCHEMA_INVALID'
                            )),
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );
        CREATE INDEX idx_inference_ledger_tenant_time
            ON inference_ledger (tenant_id, created_at DESC);

        CREATE TABLE watchlists (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            source_kind     TEXT NOT NULL CHECK (source_kind IN (
                                'ARXIV',
                                'RSS',
                                'GITHUB',
                                'YOUTUBE',
                                'OPENALEX',
                                'MANUAL'
                            )),
            identifier      TEXT NOT NULL,
            label           TEXT NOT NULL,
            cadence_hours   INT NOT NULL DEFAULT 24 CHECK (cadence_hours >= 1),
            is_enabled      BOOLEAN NOT NULL DEFAULT TRUE,
            last_polled_at  TIMESTAMPTZ,
            config_json     JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (tenant_id, source_kind, identifier)
        );

        CREATE TABLE sources (
            id                          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id                   UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            watchlist_id                UUID REFERENCES watchlists(id) ON DELETE SET NULL,
            source_kind                 TEXT NOT NULL CHECK (source_kind IN (
                                            'ARXIV',
                                            'RSS',
                                            'GITHUB',
                                            'YOUTUBE',
                                            'OPENALEX',
                                            'PDF',
                                            'WEB',
                                            'MANUAL'
                                        )),
            external_id                 TEXT,
            canonical_url               TEXT NOT NULL,
            title                       TEXT NOT NULL,
            authors                     TEXT[] NOT NULL DEFAULT '{}',
            published_at                TIMESTAMPTZ,
            content_hash                TEXT NOT NULL,
            simhash_64                  BIGINT,
            corroboration_cluster_id    UUID,
            sensitivity                 TEXT NOT NULL DEFAULT 'PUBLIC' CHECK (sensitivity IN (
                                            'PUBLIC',
                                            'INTERNAL',
                                            'PRIVATE'
                                        )),
            injection_suspected         BOOLEAN NOT NULL DEFAULT FALSE,
            raw_text                    TEXT,
            metadata                    JSONB NOT NULL DEFAULT '{}'::jsonb,
            ingested_at                 TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (tenant_id, canonical_url),
            UNIQUE (tenant_id, content_hash)
        );
        CREATE INDEX idx_sources_cluster
            ON sources (tenant_id, corroboration_cluster_id)
            WHERE corroboration_cluster_id IS NOT NULL;
        CREATE INDEX idx_sources_simhash
            ON sources (tenant_id, simhash_64)
            WHERE simhash_64 IS NOT NULL;

        CREATE TABLE media_processing_audit (
            id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id           UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            source_id           UUID NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
            coverage_mode       TEXT NOT NULL CHECK (coverage_mode IN (
                                    'FULL_MULTIMODAL',
                                    'SAMPLED_FRAMES',
                                    'AUDIO_PLUS_KEYFRAMES',
                                    'TRANSCRIPT_ONLY'
                                )),
            duration_sec        INT CHECK (duration_sec IS NULL OR duration_sec >= 0),
            frames_sampled      INT NOT NULL DEFAULT 0 CHECK (frames_sampled >= 0),
            provider_key        TEXT,
            notes               TEXT,
            processed_at        TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );

        CREATE TABLE source_chunks (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            source_id       UUID NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
            chunk_index     INT NOT NULL CHECK (chunk_index >= 0),
            text_content    TEXT NOT NULL,
            char_start      INT NOT NULL CHECK (char_start >= 0),
            char_end        INT NOT NULL CHECK (char_end >= char_start),
            embedding       halfvec(384),
            tsv             tsvector GENERATED ALWAYS AS (
                                to_tsvector('english', coalesce(text_content, ''))
                            ) STORED,
            metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (source_id, chunk_index)
        );
        CREATE INDEX idx_source_chunks_embedding_hnsw
            ON source_chunks USING hnsw (embedding halfvec_cosine_ops);
        CREATE INDEX idx_source_chunks_tsv_gin
            ON source_chunks USING gin (tsv);
        CREATE INDEX idx_source_chunks_tenant_source
            ON source_chunks (tenant_id, source_id);

        CREATE TABLE entities (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            canonical_name  TEXT NOT NULL,
            entity_type     TEXT NOT NULL,
            aliases         TEXT[] NOT NULL DEFAULT '{}',
            merged_into_id  UUID REFERENCES entities(id) ON DELETE SET NULL,
            metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CHECK (merged_into_id IS NULL OR merged_into_id <> id)
        );
        CREATE INDEX idx_entities_name_trgm
            ON entities USING gin (canonical_name gin_trgm_ops);
        CREATE INDEX idx_entities_tenant_type
            ON entities (tenant_id, entity_type);

        CREATE TABLE claims (
            id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id               UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            subject_entity_id       UUID REFERENCES entities(id) ON DELETE SET NULL,
            statement               TEXT NOT NULL,
            claim_type              TEXT NOT NULL DEFAULT 'FACTUAL',
            epistemic_status        TEXT NOT NULL DEFAULT 'UNVERIFIED' CHECK (epistemic_status IN (
                                        'UNVERIFIED',
                                        'SUPPORTED',
                                        'CORROBORATED',
                                        'CONTESTED',
                                        'REFUTED',
                                        'SUPERSEDED'
                                    )),
            extracted_by_family     TEXT NOT NULL,
            audited_by_family       TEXT,
            valid_from              TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            valid_to                TIMESTAMPTZ,
            recorded_at             TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            superseded_at           TIMESTAMPTZ,
            created_at              TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CHECK (valid_to IS NULL OR valid_to > valid_from),
            CHECK (audited_by_family IS NULL OR audited_by_family <> extracted_by_family)
        );
        CREATE INDEX idx_claims_tenant_status
            ON claims (tenant_id, epistemic_status, recorded_at DESC);

        CREATE TABLE claim_evidence (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            claim_id        UUID NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
            source_id       UUID NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
            chunk_id        UUID REFERENCES source_chunks(id) ON DELETE SET NULL,
            quote_excerpt   TEXT NOT NULL CHECK (char_length(quote_excerpt) BETWEEN 15 AND 500),
            quote_verified  BOOLEAN NOT NULL DEFAULT FALSE,
            char_start      INT CHECK (char_start IS NULL OR char_start >= 0),
            char_end        INT CHECK (
                                char_end IS NULL
                                OR (char_start IS NOT NULL AND char_end >= char_start)
                            ),
            stance          TEXT NOT NULL DEFAULT 'SUPPORTS' CHECK (stance IN (
                                'SUPPORTS',
                                'REFUTES',
                                'CONTEXT'
                            )),
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );
        CREATE INDEX idx_claim_evidence_claim
            ON claim_evidence (tenant_id, claim_id);

        CREATE TABLE entity_relations (
            id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id           UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            subject_entity_id   UUID NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            predicate           TEXT NOT NULL,
            object_entity_id    UUID NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            claim_id            UUID REFERENCES claims(id) ON DELETE SET NULL,
            valid_from          TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            valid_to            TIMESTAMPTZ,
            created_at          TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CHECK (subject_entity_id <> object_entity_id),
            CHECK (valid_to IS NULL OR valid_to > valid_from)
        );

        CREATE TABLE claim_contradictions (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            claim_a_id      UUID NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
            claim_b_id      UUID NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
            resolution_note TEXT,
            resolved_at     TIMESTAMPTZ,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CHECK (claim_a_id < claim_b_id),
            UNIQUE (claim_a_id, claim_b_id)
        );

        CREATE TABLE open_questions (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            question_text   TEXT NOT NULL,
            status          TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN (
                                'OPEN',
                                'INVESTIGATING',
                                'ANSWERED',
                                'DISMISSED'
                            )),
            priority_score  NUMERIC(5,2) NOT NULL DEFAULT 1.0,
            linked_claim_id UUID REFERENCES claims(id) ON DELETE SET NULL,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );

        CREATE TABLE trend_signals (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            topic_key       TEXT NOT NULL,
            window_start    TIMESTAMPTZ NOT NULL,
            window_end      TIMESTAMPTZ NOT NULL,
            mention_count   INT NOT NULL DEFAULT 0 CHECK (mention_count >= 0),
            velocity_score  NUMERIC(10,4) NOT NULL DEFAULT 0.0,
            metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CHECK (window_end > window_start)
        );

        CREATE TABLE forecasts (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            question_text   TEXT NOT NULL,
            p_forecast      NUMERIC(3,2) NOT NULL CHECK (
                                p_forecast IN (0.10, 0.25, 0.50, 0.75, 0.90)
                            ),
            resolution_date DATE NOT NULL,
            outcome         SMALLINT CHECK (outcome IS NULL OR outcome IN (0, 1)),
            brier_score     NUMERIC(6,4) GENERATED ALWAYS AS (
                                CASE
                                    WHEN outcome IS NULL THEN NULL
                                    ELSE (
                                        (p_forecast - outcome::numeric)
                                        * (p_forecast - outcome::numeric)
                                    )
                                END
                            ) STORED,
            resolved_at     TIMESTAMPTZ,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );

        CREATE TABLE experiments (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            name            TEXT NOT NULL,
            hypothesis      TEXT NOT NULL,
            status          TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN (
                                'DRAFT',
                                'RUNNING',
                                'COMPLETED',
                                'CANCELLED'
                            )),
            config_json     JSONB NOT NULL DEFAULT '{}'::jsonb,
            metrics_json    JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );

        CREATE TABLE execution_events (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            run_id          UUID REFERENCES research_runs(id) ON DELETE CASCADE,
            task_id         UUID REFERENCES dag_tasks(id) ON DELETE SET NULL,
            event_type      TEXT NOT NULL,
            payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );
        CREATE INDEX idx_execution_events_run_time
            ON execution_events (tenant_id, run_id, created_at DESC);
        """
    )

    for table in TENANT_SCOPED_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY tenant_iso ON {table}
                USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
                WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
            """
        )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION reserve_provider_quota(
            p_provider_key  TEXT,
            p_lane          TEXT,
            p_est_tokens    INT,
            p_est_media_sec INT,
            p_is_retry      BOOLEAN
        )
        RETURNS TABLE(granted BOOLEAN, retry_after_sec NUMERIC, reason TEXT)
        LANGUAGE plpgsql
        AS $$
        DECLARE
            v_now           TIMESTAMPTZ := clock_timestamp();
            v_row           provider_buckets%ROWTYPE;
            v_elapsed       NUMERIC;
            v_rpm_avail     NUMERIC;
            v_tpm_avail     NUMERIC;
            v_floor         NUMERIC;
            v_retry_cap     INT;
            v_retry_after   NUMERIC;
        BEGIN
            SELECT * INTO v_row
            FROM provider_buckets
            WHERE provider_key = p_provider_key
            FOR UPDATE;

            IF NOT FOUND THEN
                RETURN QUERY SELECT FALSE, 60.0::numeric, 'PROVIDER_NOT_FOUND'::text;
                RETURN;
            END IF;

            IF v_row.is_disabled THEN
                RETURN QUERY SELECT FALSE, 3600.0::numeric, 'PROVIDER_DISABLED'::text;
                RETURN;
            END IF;

            IF v_row.circuit_state IN ('OPEN', 'DISABLED_AUTH') THEN
                v_retry_after := GREATEST(
                    1.0,
                    EXTRACT(EPOCH FROM (
                        COALESCE(v_row.cooldown_until, v_now + interval '60 seconds') - v_now
                    ))
                );
                RETURN QUERY SELECT FALSE, v_retry_after, ('CIRCUIT_' || v_row.circuit_state)::text;
                RETURN;
            END IF;

            IF v_row.cooldown_until IS NOT NULL AND v_row.cooldown_until > v_now THEN
                v_retry_after := GREATEST(0.5, EXTRACT(EPOCH FROM (v_row.cooldown_until - v_now)));
                RETURN QUERY SELECT FALSE, v_retry_after, 'COOLDOWN_ACTIVE'::text;
                RETURN;
            END IF;

            -- Reset daily counters once the window rolls over.
            IF v_row.rpd_reset_at <= v_now THEN
                v_row.rpd_used := 0;
                v_row.retry_calls_used := 0;
                v_row.media_sec_used := 0;
                v_row.rpd_reset_at := date_trunc('day', v_now) + interval '1 day';
            END IF;

            -- Continuous token bucket refill for RPM and TPM.
            v_elapsed := GREATEST(0.0, EXTRACT(EPOCH FROM (v_now - v_row.last_refill_at)));
            v_rpm_avail := LEAST(
                v_row.rpm_burst::numeric,
                v_row.rpm_tokens_avail + v_elapsed * (v_row.rpm_limit::numeric / 60.0)
            );
            v_tpm_avail := LEAST(
                v_row.tpm_limit::numeric,
                v_row.tpm_tokens_avail + v_elapsed * (v_row.tpm_limit::numeric / 60.0)
            );

            -- Persist refill state even if request is denied below.
            UPDATE provider_buckets
            SET rpd_used         = v_row.rpd_used,
                retry_calls_used = v_row.retry_calls_used,
                media_sec_used   = v_row.media_sec_used,
                rpd_reset_at     = v_row.rpd_reset_at,
                rpm_tokens_avail = v_rpm_avail,
                tpm_tokens_avail = v_tpm_avail,
                last_refill_at   = v_now,
                updated_at       = v_now
            WHERE provider_key = p_provider_key;

            -- Enforce WFQ daily floor per priority lane.
            v_floor := CASE p_lane
                WHEN 'P0_INTERACTIVE'     THEN 0.98
                WHEN 'P1_SCHEDULED_BRIEF' THEN 0.85
                WHEN 'P2_OBSERVE_ENRICH'  THEN 0.70
                WHEN 'P3_ANTICIPATE_BG'   THEN 0.55
                ELSE 0.55
            END;

            IF v_row.rpd_limit > 0 AND v_row.rpd_used >= FLOOR(v_row.rpd_limit * v_floor) THEN
                v_retry_after := GREATEST(1.0, EXTRACT(EPOCH FROM (v_row.rpd_reset_at - v_now)));
                RETURN QUERY SELECT FALSE, v_retry_after, 'WFQ_DAILY_FLOOR_EXCEEDED'::text;
                RETURN;
            END IF;

            -- Enforce 10% hard cap on retry calls.
            IF p_is_retry AND v_row.rpd_limit > 0 THEN
                v_retry_cap := GREATEST(1, FLOOR(v_row.rpd_limit * 0.10)::int);
                IF v_row.retry_calls_used >= v_retry_cap THEN
                    v_retry_after := GREATEST(
                        1.0,
                        EXTRACT(EPOCH FROM (v_row.rpd_reset_at - v_now))
                    );
                    RETURN QUERY SELECT FALSE, v_retry_after, 'RETRY_CAP_EXCEEDED'::text;
                    RETURN;
                END IF;
            END IF;

            -- Enforce daily media seconds cap when requested.
            IF p_est_media_sec > 0
               AND v_row.media_sec_limit > 0
               AND (v_row.media_sec_used + p_est_media_sec) > v_row.media_sec_limit THEN
                v_retry_after := GREATEST(1.0, EXTRACT(EPOCH FROM (v_row.rpd_reset_at - v_now)));
                RETURN QUERY SELECT FALSE, v_retry_after, 'MEDIA_QUOTA_EXCEEDED'::text;
                RETURN;
            END IF;

            -- Enforce in-flight concurrency cap.
            IF v_row.inflight_count >= v_row.max_concurrency THEN
                RETURN QUERY SELECT FALSE, 0.5::numeric, 'MAX_CONCURRENCY_REACHED'::text;
                RETURN;
            END IF;

            -- Enforce RPM token bucket.
            IF v_rpm_avail < 1.0 THEN
                v_retry_after := GREATEST(
                    0.05,
                    (1.0 - v_rpm_avail) / (v_row.rpm_limit::numeric / 60.0)
                );
                RETURN QUERY SELECT FALSE, v_retry_after, 'RPM_EXHAUSTED'::text;
                RETURN;
            END IF;

            -- Enforce TPM token bucket.
            IF p_est_tokens > 0 AND v_tpm_avail < p_est_tokens::numeric THEN
                v_retry_after := GREATEST(
                    0.05,
                    (p_est_tokens::numeric - v_tpm_avail) / (v_row.tpm_limit::numeric / 60.0)
                );
                RETURN QUERY SELECT FALSE, v_retry_after, 'TPM_EXHAUSTED'::text;
                RETURN;
            END IF;

            -- Reserve quota atomically.
            UPDATE provider_buckets
            SET rpm_tokens_avail = v_rpm_avail - 1.0,
                tpm_tokens_avail = GREATEST(0.0, v_tpm_avail - GREATEST(0, p_est_tokens)::numeric),
                rpd_used         = v_row.rpd_used + 1,
                retry_calls_used = v_row.retry_calls_used + CASE WHEN p_is_retry THEN 1 ELSE 0 END,
                media_sec_used   = v_row.media_sec_used + GREATEST(0, p_est_media_sec),
                inflight_count   = v_row.inflight_count + 1,
                last_refill_at   = v_now,
                updated_at       = v_now
            WHERE provider_key = p_provider_key;

            RETURN QUERY SELECT TRUE, 0.0::numeric, 'GRANTED'::text;
        END;
        $$;

        CREATE OR REPLACE FUNCTION reconcile_provider_quota(
            p_provider_key  TEXT,
            p_est_tokens    INT,
            p_actual_tokens INT,
            p_cooldown_sec  NUMERIC DEFAULT NULL
        )
        RETURNS VOID
        LANGUAGE plpgsql
        AS $$
        DECLARE
            v_now TIMESTAMPTZ := clock_timestamp();
        BEGIN
            UPDATE provider_buckets
            SET inflight_count   = GREATEST(0, inflight_count - 1),
                tpm_tokens_avail = LEAST(
                    tpm_limit::numeric,
                    GREATEST(0.0, tpm_tokens_avail + (p_est_tokens - p_actual_tokens)::numeric)
                ),
                cooldown_until   = CASE
                    WHEN p_cooldown_sec IS NOT NULL AND p_cooldown_sec > 0 THEN
                        GREATEST(
                            COALESCE(cooldown_until, v_now),
                            v_now + make_interval(secs => p_cooldown_sec::double precision)
                        )
                    ELSE cooldown_until
                END,
                updated_at       = v_now
            WHERE provider_key = p_provider_key;
        END;
        $$;
        """
    )

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nexus_app') THEN
                GRANT USAGE ON SCHEMA public TO nexus_app;
                GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO nexus_app;
                GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO nexus_app;
                GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO nexus_app;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS reconcile_provider_quota(TEXT, INT, INT, NUMERIC);")
    op.execute("DROP FUNCTION IF EXISTS reserve_provider_quota(TEXT, TEXT, INT, INT, BOOLEAN);")

    for table in reversed(TENANT_SCOPED_TABLES):
        op.execute(f"DROP POLICY IF EXISTS tenant_iso ON {table};")

    op.execute(
        """
        DROP TABLE IF EXISTS execution_events CASCADE;
        DROP TABLE IF EXISTS experiments CASCADE;
        DROP TABLE IF EXISTS forecasts CASCADE;
        DROP TABLE IF EXISTS trend_signals CASCADE;
        DROP TABLE IF EXISTS open_questions CASCADE;
        DROP TABLE IF EXISTS claim_contradictions CASCADE;
        DROP TABLE IF EXISTS entity_relations CASCADE;
        DROP TABLE IF EXISTS claim_evidence CASCADE;
        DROP TABLE IF EXISTS claims CASCADE;
        DROP TABLE IF EXISTS entities CASCADE;
        DROP TABLE IF EXISTS source_chunks CASCADE;
        DROP TABLE IF EXISTS media_processing_audit CASCADE;
        DROP TABLE IF EXISTS sources CASCADE;
        DROP TABLE IF EXISTS watchlists CASCADE;
        DROP TABLE IF EXISTS inference_ledger CASCADE;
        DROP TABLE IF EXISTS inference_cache CASCADE;
        DROP TABLE IF EXISTS provider_buckets CASCADE;
        DROP TABLE IF EXISTS artifacts CASCADE;
        DROP TABLE IF EXISTS dag_edges CASCADE;
        DROP TABLE IF EXISTS dag_tasks CASCADE;
        DROP TABLE IF EXISTS research_runs CASCADE;
        DROP TABLE IF EXISTS tenants CASCADE;
        """
    )
