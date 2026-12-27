"""Memo-aware rerun facade options for the combined JobQueries arm."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from server.app.db.connection import DatabaseConnection
from server.app.jobs.atomic_mutations import mark_nodes_for_rerun


class NodeMemoControlQueriesMixin:
    @staticmethod
    def mark_nodes_for_memo_force_rerun_in_transaction(
        conn: DatabaseConnection,
        job_id: str,
        node_keys: Sequence[str],
        downstream_map: dict[str, list[str]],
        *,
        staged_artifact_names: frozenset[str] | set[str] = frozenset(),
    ) -> list[dict[str, Any]]:
        return mark_nodes_for_rerun(
            conn,
            job_id,
            node_keys,
            downstream_map,
            staged_artifact_names=staged_artifact_names,
            memo_force_recompute=True,
        )
