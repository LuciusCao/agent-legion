"""Node-code draft saves with transaction-bound action acceptance (#1636)."""

from __future__ import annotations

from typing import Any, cast

from server.app.services.node_code_validation import _entity_key, code_hash, validate_node_code
from server.app.services.node_codes import NodeCodeService, _to_row
from server.app.services.versioned_entities import VersionedEntity


class StudioAgentNodeCodeVersions(NodeCodeService):
    def save_action_draft(
        self,
        workspace_id: str,
        node_key: str,
        code: str,
        created_by: str,
        change_note: str | None,
        expected_draft_hash: str | None,
        request_id: str,
    ) -> dict[str, Any]:
        self._require_enabled()
        validate_node_code(code, self._max_code_bytes)

        def record_acceptance(conn: Any, entity: VersionedEntity) -> None:
            cast(Any, self._store.dsn).record_studio_agent_node_code_acceptance_tx(
                conn,
                request_id,
                entity.id,
                {
                    "node_code_version": entity.version,
                    "node_code_hash": entity.definition_hash,
                },
            )

        entity = self._store.save_draft(
            _entity_key(workspace_id, node_key),
            {"code": code, "change_note": change_note},
            code_hash(code),
            workspace_id,
            created_by,
            expected_hash=expected_draft_hash,
            after_save=record_acceptance,
        )
        return _to_row(entity)
