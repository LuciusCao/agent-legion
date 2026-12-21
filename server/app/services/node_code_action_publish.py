"""Node-code publish actions with acceptance and lock-checked snapshot recovery."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any, cast

from server.app.services.job_errors import ConflictError
from server.app.services.node_code_action_save import StudioAgentNodeCodeVersions
from server.app.services.studio_agent_action_support import node_code_marker
from server.app.services.versioned_entities import VersionedEntity

PublishGuard = Callable[[Any], None]


def _action_result(node_key: str, row: Any) -> dict[str, Any]:
    version = getattr(row, "version", None) or int(row["version"])
    digest = getattr(row, "definition_hash", None) or str(row["code_hash"])
    return {"node_key": node_key, "node_code_version": version, "node_code_hash": digest}


def _snapshot(versions: list[dict[str, Any]]) -> str:
    rows = [
        {
            "id": str(row["id"]),
            "version": int(row["version"]),
            "status": str(row["status"]),
            "code_hash": str(row["code_hash"]),
        }
        for row in sorted(versions, key=lambda row: str(row["id"]))
    ]
    raw = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _snapshot_matches(row: dict[str, Any], versions: list[dict[str, Any]], expected: str) -> bool:
    try:
        snapshot = node_code_marker(row).get("node_code_snapshot")
    except (AttributeError, ConflictError):
        return False
    retry = any(c["status"] == "draft" and c["code_hash"] == expected for c in versions)
    return retry and snapshot == _snapshot(versions)


class StudioAgentNodeCodePublishActions(StudioAgentNodeCodeVersions):
    def needs_initialization(self, row: dict[str, Any]) -> bool:
        try:
            return bool(node_code_marker(row) == {})
        except ConflictError:
            return False

    def accepting_snapshot(self, row: dict[str, Any], action: dict[str, Any]) -> dict[str, str]:
        target, node_key = str(row["target_workspace_id"]), str(action["node_key"])
        return {"node_code_snapshot": _snapshot(self.list_versions(target, target, node_key))}

    def publish_action(self, row: dict, action: dict, before_publish: PublishGuard) -> dict:
        target, node_key = str(row["target_workspace_id"]), str(action["node_key"])

        def record_acceptance(conn: Any, entity: VersionedEntity) -> None:
            cast(Any, self._store.dsn).record_studio_agent_node_code_acceptance_tx(
                conn, str(row["id"]), entity.id, _action_result(node_key, entity)
            )

        def guard(conn: Any) -> None:
            before_publish(conn)
            versions = cast(Any, self._store.dsn).list_node_code_versions_on(
                conn, target, target, node_key
            )
            if not _snapshot_matches(row, versions, str(action["expected_draft_hash"])):
                raise ConflictError("Node code accepting snapshot changed")

        published = self.publish(
            target, target, node_key, str(action["expected_draft_hash"]), guard, record_acceptance
        )
        return _action_result(node_key, published)

    def recover_action(self, row: dict, action: dict) -> tuple[dict | None, bool]:
        target, node_key = str(row["target_workspace_id"]), str(action["node_key"])
        expected = action["expected_draft_hash"]
        queries = cast(Any, self._store.dsn)
        acceptance = queries.get_studio_agent_node_code_acceptance(str(row["id"]))
        if acceptance is not None:
            try:
                receipt = json.loads(str(acceptance["result_json"]))
                version = receipt.get("node_code_version")
                if type(version) is not int:
                    raise ValueError("invalid acceptance version")
            except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
                raise ConflictError("Node code acceptance integrity check failed") from None
            entity = self.get_code_by_version(target, target, node_key, version)
            if (
                entity is not None
                and acceptance["entity_id"] == entity["id"]
                and receipt == _action_result(node_key, entity)
                and entity["code_hash"] == expected
                and entity["created_by"] != "system"
                and entity["status"] in {"published", "archived"}
            ):
                return _action_result(node_key, entity), True
            raise ConflictError("Node code acceptance identity check failed")
        marker = node_code_marker(row)
        if marker == {}:
            return None, False
        if type(marker) is not dict or marker.get("accepting") is not True:
            raise ConflictError("Node code publish acceptance integrity check failed")
        versions = self.list_versions(target, target, node_key)
        try:
            if _snapshot_matches(row, versions, expected):
                return None, False
        except (AttributeError, TypeError, json.JSONDecodeError):
            raise ConflictError("Node code accepting snapshot integrity check failed") from None
        raise ConflictError("Node code publish outcome is uncertain; recovery is required")
