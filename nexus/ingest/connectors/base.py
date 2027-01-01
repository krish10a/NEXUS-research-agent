"""Uniform connector output schema for Tier-0 observatory ingestion."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class ConnectorItem:
    """Normalized source item emitted by every Tier-0 connector."""

    source_kind: str
    external_id: str
    url: str
    title: str
    text: str
    authors: list[str] = field(default_factory=list)
    published_at: datetime | None = None
    origin_org: str | None = None
    authority_tier: int = 3
    etag: str | None = None
    last_modified: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
