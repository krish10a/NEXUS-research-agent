"""Persistent ChatGPT-style chats, messages, evidence chunks & Telegram dedup.

Revision ID: 0005_persistent_chats
Revises: 0004_m5_schema
Create Date: 2027-01-02
"""

from __future__ import annotations

from alembic import op

revision = "0005_persistent_chats"
down_revision = "0004_m5_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS chat_sessions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            title TEXT NOT NULL DEFAULT 'New Chat',
            channel TEXT NOT NULL DEFAULT 'web' CHECK (channel IN ('web', 'telegram')),
            external_chat_id TEXT,
            pinned BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_chat_sessions_tenant_updated
            ON chat_sessions (tenant_id, pinned DESC, updated_at DESC);

        CREATE TABLE IF NOT EXISTS chat_messages (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            session_id UUID NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
            content_md TEXT NOT NULL,
            route_mode TEXT,
            status TEXT NOT NULL DEFAULT 'done' CHECK (status IN ('streaming', 'done', 'error')),
            monitor_events JSONB NOT NULL DEFAULT '[]'::jsonb,
            citations JSONB NOT NULL DEFAULT '[]'::jsonb,
            sources_used JSONB NOT NULL DEFAULT '[]'::jsonb,
            follow_ups JSONB NOT NULL DEFAULT '[]'::jsonb,
            meta_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_chat_messages_session_time
            ON chat_messages (session_id, created_at ASC);

        CREATE TABLE IF NOT EXISTS chat_evidence_chunks (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            session_id UUID NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            source_url TEXT NOT NULL,
            source_title TEXT NOT NULL,
            platform TEXT NOT NULL,
            read_mode TEXT NOT NULL,
            chunk_index INT NOT NULL,
            locator TEXT,
            content TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_chat_chunks_session
            ON chat_evidence_chunks (session_id, source_url, chunk_index);

        CREATE TABLE IF NOT EXISTS telegram_updates (
            update_id BIGINT PRIMARY KEY,
            received_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )

    for tbl in ("chat_sessions", "chat_messages", "chat_evidence_chunks"):
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            DROP POLICY IF EXISTS tenant_iso ON {tbl};
            CREATE POLICY tenant_iso ON {tbl}
                USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
                WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
            """
        )

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nexus_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON
                    chat_sessions, chat_messages, chat_evidence_chunks, telegram_updates
                TO nexus_app;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS telegram_updates;
        DROP TABLE IF EXISTS chat_evidence_chunks;
        DROP TABLE IF EXISTS chat_messages;
        DROP TABLE IF EXISTS chat_sessions;
        """
    )
