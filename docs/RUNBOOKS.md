# NEXUS v4.0 Operator Runbooks

## 1. Quota Exhaustion (`WAITING_QUOTA`)
- Inspect `GET /api/v1/ops/health` or `/ops` Control Cockpit.
- Confirm which provider hit `RPM`, `TPM`, `WFQ_DAILY_FLOOR_EXCEEDED`, or `RETRY_CAP_EXCEEDED`.
- `WAITING_QUOTA` never burns `attempt_count`; Tier-0 ingestion continues unaffected.
- Optional: run `scripts/local_worker.py --profile local-fallback` to drain private/local tasks on Ollama.

## 2. Database Storage > 800 MB
- Run `POST /api/v1/ops/compact` with `{"aggressive": false}` (or `true` above 850 MB).
- Compaction prunes expired `inference_cache`, old `execution_events`, old `inference_ledger`, and unlinked low-authority `source_chunks` — never `sources` or `claims`.

## 3. Provider Key Rotation (`DISABLED_AUTH`)
- Rotate key in provider console and GitHub/Vercel secrets.
- Reset bucket in Postgres:
  ```sql
  UPDATE provider_buckets
  SET circuit_state = 'CLOSED', is_disabled = FALSE, consec_failures = 0, cooldown_until = NULL
  WHERE provider_key = '<key>';
  ```

## 4. Encrypted Backup Restore Drill
- Export backup with `nexus.ops.backup.create_encrypted_backup(pool, path, fernet_key)`.
- Restore into a clean Postgres database via `restore_encrypted_backup(pool, path, fernet_key)`.
- Verify SHA-256 manifest checksum matches and `SELECT COUNT(*) FROM claims` matches source DB.
