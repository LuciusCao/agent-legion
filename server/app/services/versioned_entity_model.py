"""Shared versioned-entity row model, kept separate from lifecycle SQL."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

EntityType = Literal["node_code", "agent", "executor", "preview_panel"]
EntityStatus = Literal["draft", "published", "archived"]


@dataclass(frozen=True)
class VersionedEntity:
    id: str
    entity_type: EntityType
    workspace_id: str | None
    entity_key: str
    version: int
    status: EntityStatus
    definition: dict[str, Any]
    definition_hash: str
    created_by: str
    created_at: datetime
    published_at: datetime | None


def to_entity(row: dict[str, Any]) -> VersionedEntity:
    return VersionedEntity(
        id=str(row["id"]),
        entity_type=row["entity_type"],
        workspace_id=row["workspace_id"],
        entity_key=str(row["entity_key"]),
        version=int(row["version"]),
        status=row["status"],
        definition=json.loads(row["definition_json"]),
        definition_hash=str(row["definition_hash"]),
        created_by=str(row["created_by"]),
        created_at=row["created_at"],
        published_at=row["published_at"],
    )
