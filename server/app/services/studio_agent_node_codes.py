"""Node-code read/draft and confirmed-publish composition for studio-agent tools.

Split from ``studio_agent_tools`` (budget): resolves the node's capability
label from the active revision, applies the ``expected_capability`` contract
(existing node → exact string match, mismatch is a 400; unknown node →
skeleton draft only when the declaration is non-null, including ``''``), and
mirrors the Studio read of effective code plus any pending draft.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from server.app.services import studio_agent_action_support as action_support
from server.app.services.job_errors import ConflictError, InvalidOperationError, NotFoundError
from server.app.services.node_code_action_publish import StudioAgentNodeCodePublishActions
from server.app.services.node_codes import NodeCodeService as NodeCodeService
from server.app.workflows.definition import workflow_definition_from_dict
from server.app.workflows.start_node import START_NODE_TYPE

if TYPE_CHECKING:
    from server.app.jobs import JobQueries
    from server.app.settings import Settings

PublishActions = StudioAgentNodeCodePublishActions


class StudioAgentNodeCodeTools:
    """Node-code reads/drafts plus the full-session-confirmed publish domain."""

    def __init__(self, job_db: JobQueries, settings: Settings) -> None:
        self._job_db = job_db
        self._settings = settings

    def _service(self) -> PublishActions:
        wf = self._settings.executor_runtime.workflows
        return PublishActions(self._job_db, wf.custom_nodes_enabled, wf.node_code_max_bytes)

    def _revision_node_capability(
        self, revision: dict[str, Any] | None, node_key: str, code_only: bool = False
    ) -> str | None:
        if revision is None:
            return None
        definition = workflow_definition_from_dict(json.loads(str(revision["definition_json"])))
        node = definition.nodes.get(node_key)
        if node is None or node.node_type == START_NODE_TYPE:
            # Start nodes never execute: treat them as unknown so no orphan
            # node-code draft can be saved for them.
            return None
        return None if code_only and node.node_type != "code" else node.capability

    def _reject_start_node(self, workspace_id: str, workflow_key: str, node_key: str) -> None:
        """404 only for start nodes of the active revision (never execute, no
        code to read or draft). Draft-only/skeleton nodes stay readable and
        writable so an agent can save code before the workflow revision exists."""
        revision = self._job_db.get_active_workflow_revision(workspace_id, workflow_key)
        if revision is None:
            return
        definition = workflow_definition_from_dict(json.loads(str(revision["definition_json"])))
        node = definition.nodes.get(node_key)
        if node is not None and node.node_type == START_NODE_TYPE:
            raise NotFoundError(f"Unknown workflow node: {node_key}")

    def save_draft(
        self,
        workspace_id: str,
        workflow_key: str,
        node_key: str,
        code: str,
        created_by: str,
        change_note: str | None,
        expected_capability: str | None = None,
    ) -> dict[str, Any]:
        self._reject_start_node(workspace_id, workflow_key, node_key)
        revision = self._job_db.get_active_workflow_revision(workspace_id, workflow_key)
        capability = self._revision_node_capability(revision, node_key)
        if capability is None and expected_capability is None:
            # Historic 404s; with expected_capability set, a missing node is a
            # skeleton draft for a node the not-yet-published workflow draft
            # will introduce (no revision to validate against).
            raise NotFoundError(
                "No active workflow revision"
                if revision is None
                else f"Unknown workflow node: {node_key}"
            )
        if capability is not None and expected_capability not in (None, capability):
            raise InvalidOperationError(
                f"Node {node_key} capability mismatch: the active workflow revision "
                f"binds {capability!r}, but expected_capability declares {expected_capability!r}"
            )
        return self._service().save_draft(
            workspace_id, workflow_key, node_key, code, created_by, change_note
        )

    def validate_request(self, target: str, action: dict, revision=None, draft=True) -> None:
        node_key = str(action["node_key"])
        revision = revision or self._job_db.get_active_workflow_revision(target, target)
        capability = self._revision_node_capability(revision, node_key, code_only=True)
        if capability is None:
            raise NotFoundError(f"Unknown workflow code node: {node_key}")
        if capability != action["expected_capability"]:
            raise ConflictError("Node capability changed; reload and retry")
        if draft:
            state = self.get_state(target, target, node_key)
            if state.get("draft_code_hash") != action["expected_draft_hash"]:
                raise ConflictError("Node code draft hash changed; reload and retry")
            self._service()._check_publish_size(str(state["draft_code"]), "publish")

    def execute(self, row: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
        target = str(row["target_workspace_id"])

        def guard(conn: Any) -> None:
            revision = self._job_db.read_active_workflow_revision_on(conn, target, target)
            self.validate_request(target, action, revision, draft=False)

        return self._service().publish_action(row, action, guard)

    recover = action_support.recover_node_code_publish

    def get_state(self, workspace_id: str, workflow_key: str, node_key: str) -> dict[str, Any]:
        """Effective code plus any pending draft (mirrors the Studio read)."""
        self._reject_start_node(workspace_id, workflow_key, node_key)
        versions = self._service().list_versions(workspace_id, workflow_key, node_key)
        published = next((row for row in versions if row["status"] == "published"), None)
        # list_versions is version-descending: the first draft is the current one.
        draft = next((row for row in versions if row["status"] == "draft"), None)
        state: dict[str, Any] = {
            "has_draft": draft is not None,
            "draft_code": str(draft["code"]) if draft is not None else None,
            "draft_version": int(draft["version"]) if draft is not None else None,
            "draft_code_hash": str(draft["code_hash"]) if draft is not None else None,
        }
        if published is not None:
            if published["created_by"] == "system":
                return {**state, "origin": "builtin", "code": str(published["code"])}
            return {
                **state,
                "origin": "custom",
                "code": str(published["code"]),
                "version": int(published["version"]),
                "code_hash": str(published["code_hash"]),
            }
        return {**state, "origin": "none", "code": ""}
