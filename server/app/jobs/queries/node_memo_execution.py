"""Read-only execution identities and authority inputs for node memoization.

All conn-first helpers are static transaction riders. The only self-checkout
entry is the local dispatch identity read; no method selects secret plaintext
or ciphertext.
"""

from __future__ import annotations

import json
from typing import Any

from server.app.jobs.queries.connection import ConnectionQueriesMixin


def _revisions(rows: list[Any]) -> dict[str, str]:
    return {str(row["name"]): str(row["revision"]) for row in rows}


def _read_identity(
    conn: Any, workspace_id: str, secret_names: list[str], connection_key: str
) -> dict[str, Any]:
    workspace_revisions: dict[str, str] = {}
    if secret_names:
        workspace_revisions = _revisions(
            conn.execute(
                "select name, revision from workspace_secrets"
                " where workspace_id=%s and name=any(%s)",
                (workspace_id, sorted(set(secret_names))),
            ).fetchall()
        )
    connection = None
    instance_names: list[str] = []
    if connection_key:
        connection = conn.execute(
            "select type, enabled, config_json from external_connections where key=%s",
            (connection_key,),
        ).fetchone()
        if connection is not None:
            try:
                stored = json.loads(str(connection["config_json"] or "{}"))
            except json.JSONDecodeError:
                stored = None
            if isinstance(stored, dict):
                instance_names = sorted(
                    {
                        str(value["secret_ref"])
                        for value in stored.values()
                        if isinstance(value, dict) and set(value) == {"secret_ref"}
                    }
                )
    instance_revisions: dict[str, str] = {}
    if instance_names:
        instance_revisions = _revisions(
            conn.execute(
                "select name, revision from instance_secrets where name=any(%s)",
                (instance_names,),
            ).fetchall()
        )
    return {
        "workspace_revisions": workspace_revisions,
        "connection": dict(connection) if connection is not None else None,
        "instance_revisions": instance_revisions,
    }


class NodeMemoExecutionQueriesMixin(ConnectionQueriesMixin):
    def read_node_memo_identity(
        self, workspace_id: str, secret_names: list[str], connection_key: str
    ) -> dict[str, Any]:
        with self._connect_read() as conn:
            return _read_identity(conn, workspace_id, secret_names, connection_key)

    @staticmethod
    def read_node_memo_identity_tx(
        conn: Any, workspace_id: str, secret_names: list[str], connection_key: str
    ) -> dict[str, Any]:
        return _read_identity(conn, workspace_id, secret_names, connection_key)

    @staticmethod
    def read_workspace_secret_versions_tx(
        conn: Any, workspace_id: str, names: list[str]
    ) -> list[Any]:
        rows = conn.execute(
            "select name, ciphertext, revision from workspace_secrets"
            " where workspace_id=%s and name=any(%s)",
            (workspace_id, names),
        ).fetchall()
        return list(rows)

    @staticmethod
    def read_instance_secret_versions_tx(conn: Any, names: list[str]) -> list[Any]:
        rows = conn.execute(
            "select name, ciphertext, revision from instance_secrets where name=any(%s)",
            (names,),
        ).fetchall()
        return list(rows)

    @staticmethod
    def read_node_memo_code_text_tx(
        conn: Any,
        workspace_id: str,
        workflow_key: str,
        node_key: str,
        code_hash: str,
    ) -> str | None:
        """Read immutable code by its exact execution hash, never the latest version."""
        row = conn.execute(
            "select definition_json from versioned_entities"
            " where entity_type='node_code' and workspace_id=%s and entity_key=%s"
            " and definition_hash=%s order by version desc limit 1",
            (workspace_id, f"{workflow_key}:{node_key}", code_hash),
        ).fetchone()
        if row is None:
            return None
        try:
            definition = json.loads(str(row["definition_json"]))
        except json.JSONDecodeError:
            return None
        code = definition.get("code") if isinstance(definition, dict) else None
        return code if isinstance(code, str) else None

    @staticmethod
    def read_node_memo_run_pins_tx(conn: Any, job_id: str) -> Any:
        row = conn.execute(
            "select r.frozen_pins_json from jobs j left join runs r on r.id=j.run_id where j.id=%s",
            (job_id,),
        ).fetchone()
        return None if row is None else row["frozen_pins_json"]

    @staticmethod
    def list_node_memo_authority_objects_tx(
        conn: Any, job_id: str, node_key: str, names: list[str]
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "select name, storage_key, size_bytes, content_hash, uploaded_at from job_artifacts"
            " where job_id=%s and node_key=%s and name=any(%s) order by name",
            (job_id, node_key, names),
        ).fetchall()
        return [dict(row) for row in rows]
