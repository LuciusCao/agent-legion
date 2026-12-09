"""Schema v113 (#1613): retire the workspace default intake entity.

New ``/job-batches`` requests must name their entity explicitly; no workspace
fallback remains. The column still exists in ``postgres_schema.sql`` because
an older database replays that DDL before the migration chain and v62's
workspace-id binding copies the legacy value. Dropping it here, after v62,
keeps that historical upgrade chain readable while making the terminal fresh
and upgraded shapes identical. Queued intake payloads and historical run/job
input snapshots are frozen data and are deliberately not rewritten.
"""

from __future__ import annotations

from typing import Any


def migrate_workspace_default_entity_retirement(conn: Any) -> None:
    """Drop the retired workspace fallback, preserving all execution history."""
    conn.execute("alter table workspaces drop column if exists default_entity")


migrate_113 = migrate_workspace_default_entity_retirement
