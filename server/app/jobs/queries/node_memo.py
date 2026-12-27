"""Workspace-scoped node memo entries and their immutable source-object roots.

Creation locks and rechecks the source job, completed run and current manifest
rows before any write. Source owner cleanup therefore either commits first
(and creation fails) or observes the memo root during its fresh revalidation.
Only current per-write ``.v`` objects with verified content hashes qualify.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import uuid4

from server.app.jobs.queries.connection import ConnectionQueriesMixin
from server.app.jobs.queries.job_node_memo_events import JobNodeMemoEventQueriesMixin
from server.app.jobs.queries.node_memo_control import NodeMemoControlQueriesMixin
from server.app.jobs.queries.node_memo_execution import NodeMemoExecutionQueriesMixin
from server.app.jobs.queries.node_memo_lookup import NodeMemoLookupQueriesMixin
from server.app.jobs.queries.node_memo_publication import NodeMemoPublicationQueriesMixin
from server.app.jobs.queries.run_healing import RunHealingQueriesMixin

_HASH = re.compile(r"[0-9a-f]{64}")
_VERSION_KEY = re.compile(r"[0-9a-f]{32}")
_ENTRY_COLUMNS = """
  id, workspace_id, node_key, fingerprint_version, fingerprint_hash, code_hash,
  input_hash, effective_config_hash, source_job_id, source_node_run_id,
  source_execution_generation, status, status_reason, created_at, updated_at, closed_at
"""


def _valid_hash(value: Any, field: str) -> str:
    if not isinstance(value, str) or _HASH.fullmatch(value) is None:
        raise ValueError(f"{field} must be a lowercase SHA-256 hex digest")
    return value


def _prepare_objects(
    workspace_id: str, source_job_id: str, objects: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    if not objects:
        raise ValueError("node memo entries require at least one output object")
    prepared: list[dict[str, Any]] = []
    seen: set[str] = set()
    prefix = f"jobs/{workspace_id}/{source_job_id}/.v/"
    for raw in objects:
        if not isinstance(raw, dict):
            raise ValueError("node memo object refs must be mappings")
        name = raw.get("name")
        storage_key = raw.get("storage_key")
        size_bytes = raw.get("size_bytes")
        if not isinstance(name, str) or not name or name in seen:
            raise ValueError("node memo object names must be non-empty and unique")
        if not isinstance(storage_key, str) or not storage_key.startswith(prefix):
            raise ValueError("node memo sources must use immutable keys in the source job")
        version, separator, stored_name = storage_key[len(prefix) :].partition("/")
        if (
            not separator
            or _VERSION_KEY.fullmatch(version) is None
            or stored_name not in {name, f"{name}.gz"}
        ):
            raise ValueError("node memo sources must use immutable per-write version keys")
        if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0:
            raise ValueError("node memo object size_bytes must be a non-negative integer")
        seen.add(name)
        prepared.append(
            {
                "name": name,
                "storage_key": storage_key,
                "size_bytes": size_bytes,
                "content_hash": _valid_hash(raw.get("content_hash"), "content_hash"),
            }
        )
    return sorted(prepared, key=lambda item: str(item["name"]))


def _with_objects(entry: Any, objects: list[dict[str, Any]]) -> dict[str, Any]:
    result = dict(entry)
    result["objects"] = objects
    return result


class NodeMemoQueriesMixin(ConnectionQueriesMixin):
    def create_node_memo_entry(
        self,
        *,
        workspace_id: str,
        node_key: str,
        fingerprint_version: int,
        fingerprint_hash: str,
        code_hash: str,
        input_hash: str,
        effective_config_hash: str,
        source_job_id: str,
        source_node_run_id: int,
        source_execution_generation: int,
        objects: list[dict[str, Any]],
    ) -> dict[str, Any]:
        with self.write() as conn:
            return self.create_node_memo_entry_tx(
                conn,
                workspace_id=workspace_id,
                node_key=node_key,
                fingerprint_version=fingerprint_version,
                fingerprint_hash=fingerprint_hash,
                code_hash=code_hash,
                input_hash=input_hash,
                effective_config_hash=effective_config_hash,
                source_job_id=source_job_id,
                source_node_run_id=source_node_run_id,
                source_execution_generation=source_execution_generation,
                objects=objects,
            )

    @staticmethod
    def create_node_memo_entry_tx(
        conn: Any,
        *,
        workspace_id: str,
        node_key: str,
        fingerprint_version: int,
        fingerprint_hash: str,
        code_hash: str,
        input_hash: str,
        effective_config_hash: str,
        source_job_id: str,
        source_node_run_id: int,
        source_execution_generation: int,
        objects: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not workspace_id or not source_job_id or not node_key:
            raise ValueError("workspace, source job and node identities are required")
        if (
            isinstance(fingerprint_version, bool)
            or not isinstance(fingerprint_version, int)
            or fingerprint_version < 1
        ):
            raise ValueError("fingerprint_version must be a positive integer")
        if (
            isinstance(source_execution_generation, bool)
            or not isinstance(source_execution_generation, int)
            or source_execution_generation < 0
        ):
            raise ValueError("source_execution_generation must be a non-negative integer")
        if (
            isinstance(source_node_run_id, bool)
            or not isinstance(source_node_run_id, int)
            or source_node_run_id < 1
        ):
            raise ValueError("source_node_run_id must be a positive integer")
        identity = {
            "fingerprint_hash": _valid_hash(fingerprint_hash, "fingerprint_hash"),
            "code_hash": _valid_hash(code_hash, "code_hash"),
            "input_hash": _valid_hash(input_hash, "input_hash"),
            "effective_config_hash": _valid_hash(effective_config_hash, "effective_config_hash"),
        }
        prepared = _prepare_objects(workspace_id, source_job_id, objects)
        source_job = conn.execute(
            "select execution_generation from jobs where id=%s and workspace_id=%s for share",
            (source_job_id, workspace_id),
        ).fetchone()
        if source_job is None or int(source_job["execution_generation"]) != (
            source_execution_generation
        ):
            raise ValueError("node memo source job or execution generation is stale")
        source_run = conn.execute(
            "select id from node_runs where id=%s and job_id=%s and node_key=%s"
            " and status='completed' and execution_generation=%s for share",
            (source_node_run_id, source_job_id, node_key, source_execution_generation),
        ).fetchone()
        if source_run is None:
            raise ValueError("node memo source run is not a completed source execution")
        for obj in prepared:
            source = conn.execute(
                "select storage_key, size_bytes, content_hash from job_artifacts"
                " where job_id=%s and node_key=%s and name=%s for share",
                (source_job_id, node_key, obj["name"]),
            ).fetchone()
            if (
                source is None
                or str(source["storage_key"]) != obj["storage_key"]
                or int(source["size_bytes"]) != obj["size_bytes"]
                or str(source["content_hash"]) != obj["content_hash"]
            ):
                raise ValueError("node memo source artifact identity is stale")
        entry_id = uuid4().hex
        entry = conn.execute(
            "insert into node_memo_entries("
            " id, workspace_id, node_key, fingerprint_version, fingerprint_hash, code_hash,"
            " input_hash, effective_config_hash, source_job_id, source_node_run_id,"
            " source_execution_generation) values"
            " (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning " + _ENTRY_COLUMNS,
            (
                entry_id,
                workspace_id,
                node_key,
                fingerprint_version,
                identity["fingerprint_hash"],
                identity["code_hash"],
                identity["input_hash"],
                identity["effective_config_hash"],
                source_job_id,
                source_node_run_id,
                source_execution_generation,
            ),
        ).fetchone()
        for obj in prepared:
            conn.execute(
                "insert into node_memo_object_refs("
                " workspace_id, entry_id, name, storage_key, size_bytes, content_hash)"
                " values (%s, %s, %s, %s, %s, %s)",
                (
                    workspace_id,
                    entry_id,
                    obj["name"],
                    obj["storage_key"],
                    obj["size_bytes"],
                    obj["content_hash"],
                ),
            )
        return _with_objects(entry, prepared)

    def list_active_node_memo_entries(
        self,
        workspace_id: str,
        node_key: str,
        fingerprint_version: int,
        fingerprint_hash: str,
        *,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        _valid_hash(fingerprint_hash, "fingerprint_hash")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        with self._connect_read() as conn:
            rows = conn.execute(
                "select " + _ENTRY_COLUMNS + " from node_memo_entries"
                " where workspace_id=%s and node_key=%s and fingerprint_version=%s"
                " and fingerprint_hash=%s and status='active'"
                " order by created_at desc, id limit %s",
                (workspace_id, node_key, fingerprint_version, fingerprint_hash, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_node_memo_entry(self, workspace_id: str, entry_id: str) -> dict[str, Any] | None:
        with self._connect_read() as conn:
            entry = conn.execute(
                "select " + _ENTRY_COLUMNS + " from node_memo_entries"
                " where workspace_id=%s and id=%s",
                (workspace_id, entry_id),
            ).fetchone()
            if entry is None:
                return None
            objects = conn.execute(
                "select name, storage_key, size_bytes, content_hash, created_at, released_at"
                " from node_memo_object_refs where workspace_id=%s and entry_id=%s"
                " order by name",
                (workspace_id, entry_id),
            ).fetchall()
        return _with_objects(entry, [dict(row) for row in objects])

    def _close_node_memo_entry(
        self, workspace_id: str, entry_id: str, status: str, reason: str
    ) -> bool:
        with self.write() as conn:
            row = conn.execute(
                "update node_memo_entries set status=%s, status_reason=%s,"
                " closed_at=current_timestamp, updated_at=current_timestamp"
                " where workspace_id=%s and id=%s and status='active' returning id",
                (status, reason, workspace_id, entry_id),
            ).fetchone()
            if row is None:
                return False
            conn.execute(
                "update node_memo_object_refs set released_at=current_timestamp"
                " where workspace_id=%s and entry_id=%s and released_at is null",
                (workspace_id, entry_id),
            )
        return True

    def invalidate_node_memo_entry(
        self, workspace_id: str, entry_id: str, reason: str = "invalidated"
    ) -> bool:
        return self._close_node_memo_entry(workspace_id, entry_id, "invalidated", reason)

    def evict_node_memo_entry(
        self, workspace_id: str, entry_id: str, reason: str = "evicted"
    ) -> bool:
        return self._close_node_memo_entry(workspace_id, entry_id, "evicted", reason)


class NodeMemoRunQueriesMixin(
    JobNodeMemoEventQueriesMixin,
    NodeMemoControlQueriesMixin,
    NodeMemoExecutionQueriesMixin,
    NodeMemoLookupQueriesMixin,
    NodeMemoPublicationQueriesMixin,
    NodeMemoQueriesMixin,
    RunHealingQueriesMixin,
):
    """Compose memo persistence into the existing run-domain facade arm."""


def probe_node_memo_object_refs(conn: Any, keys: list[str], _: tuple[str, ...]) -> set[str]:
    rows = conn.execute(
        "select r.storage_key from node_memo_object_refs r"
        " join node_memo_entries e on e.workspace_id=r.workspace_id and e.id=r.entry_id"
        " where r.storage_key=any(%s) and r.released_at is null and e.status='active'",
        (keys,),
    ).fetchall()
    return {str(row["storage_key"]) for row in rows}
