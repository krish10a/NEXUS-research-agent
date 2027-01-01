"""AST guard enforcing the Gateway Zero-Bypass Rule across nexus/."""

from __future__ import annotations

import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NEXUS_DIR = PROJECT_ROOT / "nexus"
ALLOWED_ADAPTERS_DIR = NEXUS_DIR / "gateway" / "adapters"

BANNED_PREFIXES: tuple[str, ...] = (
    "openai",
    "google.genai",
    "groq",
    "ollama",
)


def _is_banned(module_name: str) -> bool:
    return any(
        module_name == prefix or module_name.startswith(f"{prefix}.")
        for prefix in BANNED_PREFIXES
    )


def _is_allowed_path(path: Path) -> bool:
    try:
        path.resolve().relative_to(ALLOWED_ADAPTERS_DIR.resolve())
        return True
    except ValueError:
        return False


def test_no_llm_sdk_imports_outside_gateway_adapters() -> None:
    violations: list[str] = []

    for py_file in sorted(NEXUS_DIR.rglob("*.py")):
        if _is_allowed_path(py_file):
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _is_banned(alias.name):
                        rel = py_file.relative_to(PROJECT_ROOT)
                        violations.append(f"{rel}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module and _is_banned(node.module):
                rel = py_file.relative_to(PROJECT_ROOT)
                violations.append(f"{rel}:{node.lineno} from {node.module} import ...")

    assert not violations, "Gateway Zero-Bypass violations found:\n" + "\n".join(violations)
