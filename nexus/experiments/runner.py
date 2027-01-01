"""Air-gapped computational experiment runner (subprocess or hardened Docker)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from nexus.db.session import tenant_transaction
from nexus.experiments.ast_guard import validate_experiment_code
from nexus.experiments.templates.registry import get_template_source

Pool = AsyncConnectionPool[AsyncConnection[Any]]

_HARNESS = """
import json
{code}
res = run_experiment({seed}, json.loads({params_json!r}))
print(json.dumps(res))
"""


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def execute_template_isolated(
    template_name: str,
    *,
    seed: int = 42,
    params: dict[str, Any] | None = None,
    backend: str = "subprocess",
    timeout_sec: int = 20,
) -> dict[str, Any]:
    """Validate AST and execute an allow-listed template with zero secrets in environment."""
    source = get_template_source(template_name)
    validate_experiment_code(source)

    params_dict = dict(params or {})
    params_json = json.dumps(params_dict, sort_keys=True)
    code_sha = _sha256_text(source)
    dataset_sha = _sha256_text(f"{seed}:{params_json}")

    script = _HARNESS.format(code=source, seed=int(seed), params_json=params_json)

    if backend == "docker":
        with tempfile.TemporaryDirectory(prefix="nexus_sbx_") as tmp_dir:
            in_dir = Path(tmp_dir) / "input"
            out_dir = Path(tmp_dir) / "output"
            in_dir.mkdir()
            out_dir.mkdir()
            script_path = in_dir / "run.py"
            script_path.write_text(script, encoding="utf-8")
            cmd = [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--pids-limit",
                "64",
                "--memory",
                "2g",
                "--cpus",
                "1.5",
                "--tmpfs",
                "/tmp:size=128m",
                "-v",
                f"{in_dir}:/input:ro",
                "-v",
                f"{out_dir}:/output:rw",
                "nexus-sandbox:latest",
                "python",
                "-I",
                "/input/run.py",
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
    else:
        # Secret-less isolated subprocess (empty env except PYTHONHASHSEED).
        env = {"PYTHONHASHSEED": str(int(seed))}
        proc = subprocess.run(
            [sys.executable, "-I", "-c", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )

    if proc.returncode != 0:
        raise RuntimeError(f"Sandbox exited {proc.returncode}: {proc.stderr.strip()[:500]}")

    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    metrics = payload.get("metrics")
    chart_spec = payload.get("chart_spec")
    if not isinstance(metrics, dict) or not isinstance(chart_spec, dict):
        raise ValueError("Sandbox output missing 'metrics' or 'chart_spec' dicts.")
    if not chart_spec.get("data"):
        raise ValueError("Sandbox chart_spec must contain non-empty 'data'.")

    return {
        "template_name": template_name,
        "code_sha256": code_sha,
        "dataset_sha256": dataset_sha,
        "seed": int(seed),
        "backend": backend,
        "metrics": metrics,
        "chart_spec": chart_spec,
    }


async def run_and_persist_experiment(
    pool: Pool,
    tenant_id: UUID | str,
    template_name: str,
    *,
    seed: int = 42,
    params: dict[str, Any] | None = None,
    backend: str = "subprocess",
    timeout_sec: int = 20,
) -> dict[str, Any]:
    """Execute template in sandbox and persist provenance + results into experiments."""
    tid = UUID(str(tenant_id))
    source = get_template_source(template_name)
    code_sha = _sha256_text(source)
    dataset_sha = _sha256_text(f"{seed}:{json.dumps(params or {}, sort_keys=True)}")

    try:
        res = execute_template_isolated(
            template_name,
            seed=seed,
            params=params,
            backend=backend,
            timeout_sec=timeout_sec,
        )
        status = "COMPLETED"
        error_detail = None
        metrics = res["metrics"]
        chart_spec = res["chart_spec"]
    except subprocess.TimeoutExpired as exc:
        status = "TIMEOUT"
        error_detail = f"Timeout after {timeout_sec}s: {exc}"
        metrics = {}
        chart_spec = None
    except Exception as exc:
        status = "FAILED"
        error_detail = f"{type(exc).__name__}: {exc}"
        metrics = {}
        chart_spec = None

    async with tenant_transaction(pool, tid) as conn:
        cur = await conn.execute(
            """
            INSERT INTO experiments (
                tenant_id, name, hypothesis, status, template_name,
                code_sha256, dataset_sha256, seed, backend,
                config_json, metrics_json, chart_spec, error_detail
            ) VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s::jsonb, %s::jsonb, %s::jsonb, %s
            )
            RETURNING id, created_at
            """,
            (
                tid,
                f"{template_name} (seed={seed})",
                f"Reproducible sandbox execution of {template_name}.",
                status,
                template_name,
                code_sha,
                dataset_sha,
                int(seed),
                backend,
                json.dumps(params or {}),
                json.dumps(metrics),
                json.dumps(chart_spec) if chart_spec is not None else None,
                error_detail,
            ),
        )
        row = await cur.fetchone()
    return {
        "id": str(row[0]),
        "status": status,
        "template_name": template_name,
        "code_sha256": code_sha,
        "dataset_sha256": dataset_sha,
        "seed": int(seed),
        "backend": backend,
        "metrics_json": metrics,
        "chart_spec": chart_spec,
        "error_detail": error_detail,
        "created_at": row[1].isoformat() if row[1] else None,
    }
