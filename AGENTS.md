# NEXUS v4.0 — Persistent Agent Rules

## Chat Output Rule
- Always use ultra-terse **Caveman** style in chat replies: telegraphic, zero fluff, zero intro/outro, zero step-by-step narration.
- Report ONLY: files created/changed, commands run, pass/fail counts, blockers.
- Code, SQL, YAML, docstrings, and tests remain clean, idiomatic, strictly typed, and production-grade.

## Architecture Invariants
1. **PostgreSQL is the sole source of truth**: job queue, DAG state, quota ledger, bi-temporal knowledge graph, pgvector `halfvec(384)`, and full-text search (`tsvector`). No LangGraph, Redis, Celery, Kafka, or Neo4j.
2. **Zero LLM orchestration**: the control plane is 100% deterministic Python + SQL.
3. **Gateway Zero-Bypass Rule**: NO imports of `openai`, `google.genai`, `groq`, `ollama`, or direct LLM HTTP endpoints anywhere outside `nexus/gateway/adapters/`. Enforced by AST unit test (`tests/unit/test_no_gateway_bypass.py`).
4. **Truth Firewall**: LLMs never set `epistemic_status` directly, never emit confidence percentages, and every extracted claim requires verbatim quote span verification (`claim_evidence.quote_verified`, `char_start`, `char_end`).
5. **Cross-family audit**: every audited claim must satisfy `audited_by_family <> extracted_by_family`.
6. **Neon PgBouncer compatibility**: always set `prepare_threshold=None` on `psycopg` 3 connections and scope tenant queries inside a transaction via `SET LOCAL app.tenant_id` (`SELECT set_config('app.tenant_id', %s, true)`).

## Tooling & Conventions
- Python 3.12 managed with `uv`.
- PowerShell / Windows-compatible commands (no `&&` chaining in PS 5.1).
- Migrations run with `DATABASE_URL_ADMIN` (fallback `DATABASE_URL_DIRECT`).
- Integration tests connect as non-superuser `nexus_app` (`NOSUPERUSER NOBYPASSRLS`) to verify RLS is genuinely enforced.
