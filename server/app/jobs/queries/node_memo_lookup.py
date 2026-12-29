"""Consistent active-entry and immutable-ref reads for exact memo lookup."""

from __future__ import annotations

import re
from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin

_HASH = re.compile(r"[0-9a-f]{64}")
_ENTRY_COLUMNS = """
  id, workspace_id, node_key, fingerprint_version, fingerprint_hash, code_hash,
  input_hash, effective_config_hash, source_job_id, source_node_run_id,
  source_execution_generation, status, status_reason, created_at, updated_at, closed_at
"""


class NodeMemoLookupQueriesMixin(ConnectionQueriesMixin):
    def list_node_memo_lookup_entries(
        self,
        workspace_id: str,
        node_key: str,
        fingerprint_version: int,
        fingerprint_hash: str,
        *,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Read candidates and all refs from one database snapshot."""
        if _HASH.fullmatch(fingerprint_hash) is None:
            raise ValueError("fingerprint_hash must be a lowercase SHA-256 hex digest")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        with self._connect_read() as conn:
            entries = conn.execute(
                "select " + _ENTRY_COLUMNS + " from node_memo_entries"
                " where workspace_id=%s and node_key=%s and fingerprint_version=%s"
                " and fingerprint_hash=%s and status='active'"
                " order by created_at desc, id limit %s",
                (workspace_id, node_key, fingerprint_version, fingerprint_hash, limit),
            ).fetchall()
            entry_ids = [str(row["id"]) for row in entries]
            refs = (
                conn.execute(
                    "select entry_id, name, storage_key, size_bytes, content_hash,"
                    " created_at, released_at from node_memo_object_refs"
                    " where workspace_id=%s and entry_id=any(%s) order by entry_id, name",
                    (workspace_id, entry_ids),
                ).fetchall()
                if entry_ids
                else []
            )
        grouped: dict[str, list[dict[str, Any]]] = {entry_id: [] for entry_id in entry_ids}
        for ref in refs:
            grouped[str(ref["entry_id"])].append(dict(ref))
        return [{**dict(entry), "objects": grouped[str(entry["id"])]} for entry in entries]
