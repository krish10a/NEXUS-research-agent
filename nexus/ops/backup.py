"""Authenticated encrypted logical JSONL backup and FK-safe idempotent restore."""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from cryptography.fernet import Fernet
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

Pool = AsyncConnectionPool[AsyncConnection[Any]]

BACKUP_TABLES: tuple[str, ...] = (
    "tenants",
    "watchlists",
    "sources",
    "media_processing_audit",
    "entities",
    "claims",
    "claim_evidence",
    "entity_relations",
    "claim_contradictions",
    "open_questions",
    "trend_signals",
    "forecasts",
    "experiments",
)

# Generated columns must be skipped during restore inserts.
_SKIP_COLS: dict[str, frozenset[str]] = {
    "forecasts": frozenset({"brier_score"}),
}


def _json_default(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Unsupported backup type: {type(value)!r}")


async def create_encrypted_backup(
    pool: Pool,
    output_path: Path | str,
    encryption_key: str | bytes,
) -> dict[str, Any]:
    """Export all durable tables to gzipped Fernet-encrypted JSONL with SHA-256 manifest."""
    key_bytes = (
        encryption_key.encode("utf-8") if isinstance(encryption_key, str) else encryption_key
    )
    fernet = Fernet(key_bytes)
    lines: list[str] = []
    counts: dict[str, int] = {}

    async with pool.connection() as conn:
        for table in BACKUP_TABLES:
            cur = await conn.execute(f"SELECT * FROM {table}")
            cols = [desc.name for desc in (cur.description or ())]
            rows = await cur.fetchall()
            counts[table] = len(rows)
            for row in rows:
                record = {c: v for c, v in zip(cols, row, strict=True)}
                lines.append(
                    json.dumps(
                        {"table": table, "row": record},
                        default=_json_default,
                        sort_keys=True,
                    )
                )

    raw_jsonl = ("\n".join(lines) + "\n").encode("utf-8") if lines else b""
    payload_sha256 = hashlib.sha256(raw_jsonl).hexdigest()
    manifest = {
        "schema_version": "4.0",
        "payload_sha256": payload_sha256,
        "table_counts": counts,
        "total_rows": sum(counts.values()),
    }
    envelope = {
        "manifest": manifest,
        "payload_gz_hex": gzip.compress(raw_jsonl).hex(),
    }
    encrypted = fernet.encrypt(json.dumps(envelope).encode("utf-8"))

    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(encrypted)
    return manifest


async def restore_encrypted_backup(
    pool: Pool,
    backup_path: Path | str,
    encryption_key: str | bytes,
) -> dict[str, int]:
    """Decrypt, verify SHA-256 manifest, and idempotently restore rows in FK-safe order."""
    key_bytes = (
        encryption_key.encode("utf-8") if isinstance(encryption_key, str) else encryption_key
    )
    fernet = Fernet(key_bytes)
    encrypted = Path(backup_path).read_bytes()
    envelope = json.loads(fernet.decrypt(encrypted).decode("utf-8"))
    manifest = envelope["manifest"]
    raw_jsonl = gzip.decompress(bytes.fromhex(envelope["payload_gz_hex"]))

    actual_sha = hashlib.sha256(raw_jsonl).hexdigest()
    if actual_sha != manifest["payload_sha256"]:
        raise ValueError(
            f"Backup checksum mismatch: expected {manifest['payload_sha256']}, got {actual_sha}."
        )

    by_table: dict[str, list[dict[str, Any]]] = {t: [] for t in BACKUP_TABLES}
    if raw_jsonl:
        for line in raw_jsonl.decode("utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            table = str(item["table"])
            if table in by_table:
                by_table[table].append(dict(item["row"]))

    restored: dict[str, int] = {}
    async with pool.connection() as conn, conn.transaction():
        for table in BACKUP_TABLES:
            rows = by_table[table]
            skip = _SKIP_COLS.get(table, frozenset())
            inserted = 0
            for row in rows:
                cols = [c for c in row if c not in skip]
                vals = [
                    json.dumps(row[c]) if isinstance(row[c], dict) else row[c]
                    for c in cols
                ]
                col_sql = ", ".join(cols)
                ph_sql = ", ".join(["%s"] * len(cols))
                cur = await conn.execute(
                    f"INSERT INTO {table} ({col_sql}) VALUES ({ph_sql}) ON CONFLICT DO NOTHING",
                    tuple(vals),
                )
                inserted += cur.rowcount or 0
            restored[table] = inserted
    return restored
