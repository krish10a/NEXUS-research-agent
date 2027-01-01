"""AST security guard for air-gapped computational experiments."""

from __future__ import annotations

import ast

ALLOWED_IMPORTS: frozenset[str] = frozenset(
    {
        "math",
        "statistics",
        "json",
        "random",
        "collections",
        "itertools",
        "numpy",
        "scipy",
        "pandas",
        "plotly",
    }
)

BANNED_IMPORTS: frozenset[str] = frozenset(
    {
        "os",
        "subprocess",
        "socket",
        "ctypes",
        "shutil",
        "urllib",
        "requests",
        "httpx",
        "pathlib",
        "sys",
        "importlib",
        "builtins",
        "pickle",
        "tempfile",
        "multiprocessing",
        "signal",
    }
)

BANNED_CALLS: frozenset[str] = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "open",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
    }
)

BANNED_ATTRS: frozenset[str] = frozenset(
    {
        "__builtins__",
        "__subclasses__",
        "__globals__",
        "__class__",
        "__bases__",
        "__mro__",
        "__code__",
    }
)


class SandboxSecurityError(ValueError):
    """Raised when experiment source code violates sandbox AST rules."""


def validate_experiment_code(source_code: str) -> None:
    """Parse Python source AST and reject unsafe imports, calls, and dunder attrs."""
    try:
        tree = ast.parse(source_code)
    except SyntaxError as exc:
        raise SandboxSecurityError(f"Syntax error in experiment code: {exc}") from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in BANNED_IMPORTS or root not in ALLOWED_IMPORTS:
                    raise SandboxSecurityError(f"Disallowed import '{alias.name}'.")
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                root = node.module.split(".", 1)[0]
                if root in BANNED_IMPORTS or root not in ALLOWED_IMPORTS:
                    raise SandboxSecurityError(f"Disallowed import from '{node.module}'.")
            else:
                raise SandboxSecurityError("Relative imports are disallowed in sandbox.")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BANNED_CALLS:
                raise SandboxSecurityError(f"Disallowed call '{node.func.id}()'.")
            if isinstance(node.func, ast.Attribute) and node.func.attr in BANNED_CALLS:
                raise SandboxSecurityError(f"Disallowed method call '{node.func.attr}()'.")
        elif isinstance(node, ast.Attribute) and node.attr in BANNED_ATTRS:
            raise SandboxSecurityError(f"Disallowed attribute access '{node.attr}'.")
