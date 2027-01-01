# NEXUS v4.0

Deterministic AI research system backed solely by PostgreSQL 16 (`pgvector`), a central inference gateway, a 7-layer Truth Firewall, FastAPI, and Next.js 15.

## Quickstart (Local Docker)

```powershell
Copy-Item .env.example .env
docker compose up -d db
uv sync --all-extras
uv run alembic upgrade head
uv run python scripts/seed_db.py
```

## Run Backend & Frontend

```powershell
# Terminal 1 — FastAPI
uv run uvicorn nexus.api.main:app --reload --port 8000

# Terminal 2 — Next.js Intelligence Studio
Set-Location web
npm install
npm run dev
```

## Verification Gates

```powershell
uv run ruff check .
uv run pytest -q
uv run python evals/golden/run_evals.py
Set-Location web; npm run build
```

## Production Topology (Zero Paid Services)
- **Database:** Neon Lakebase Postgres 16 + `pgvector` (`prepare_threshold=None`, RLS enforced on `nexus_app`).
- **Scheduled Workers:** GitHub Actions (`pulse-observe.yml`, `daily-anticipate.yml`, `worker-investigate.yml`).
- **Experiments:** Air-gapped `docker/Dockerfile.sandbox` (`--network=none`, `permissions: {}`).
- **UI:** Vercel Next.js 15 (`web/`) with adaptive polling.
