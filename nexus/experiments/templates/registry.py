"""Allow-listed template registry for air-gapped experiments."""

from __future__ import annotations

from nexus.experiments.templates.embedding_recall import EMBEDDING_RECALL_SOURCE
from nexus.experiments.templates.repo_velocity import REPO_VELOCITY_SOURCE

TEMPLATE_REGISTRY: dict[str, str] = {
    "embedding_recall": EMBEDDING_RECALL_SOURCE,
    "repo_velocity": REPO_VELOCITY_SOURCE,
}


def get_template_source(template_name: str) -> str:
    """Return source code for an allow-listed template name or raise KeyError."""
    if template_name not in TEMPLATE_REGISTRY:
        raise KeyError(
            f"Template '{template_name}' not in allow-list: {sorted(TEMPLATE_REGISTRY)}"
        )
    return TEMPLATE_REGISTRY[template_name]
