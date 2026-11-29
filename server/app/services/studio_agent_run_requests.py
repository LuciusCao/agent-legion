"""Run binding and crash-safe identity recovery for Studio Agent requests."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any

from server.app.jobs.queries.run_expansion_batches import RunExpansionBatchQueries
from server.app.services import run_batch
from server.app.services.job_errors import ConflictError, NotFoundError
from server.app.services.run_service import ITEMS_SOURCE_KIND
from server.app.services.studio_agent_cross_workspace_reads import has_control_characters
from server.app.workflows.shared_resources import declarations_for


def _result(run: dict[str, Any], batch: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "run_id": str(run["id"]),
        "run_status": str(run["status"]),
        "batch_status": str(batch["status"]) if batch is not None else None,
        "items_total": int(batch["items_total"]) if batch is not None else None,
    }


class StudioAgentRunRequests:
    def __init__(self, job_db: Any, run_service: Any) -> None:
        self._job_db = job_db
        self._run_service = run_service

    @staticmethod
    def _created_by(row: dict[str, Any]) -> str:
        return f"user:{row['confirmed_by']}:studio-agent-action:{row['id']}"

    def _expected_run_id(self, target: str, action: dict[str, Any]) -> str:
        workspace, _active_revision, definition, items = run_batch.prepare_submission(
            self._run_service, target, target, list(action["items"])
        )
        node_config, _node_code_versions = self._run_service.pipeline.resolve_node_setup(
            definition, workspace, target, target, allow_shared_resources=True
        )
        digest = {
            "workflow_key": target,
            "source_kind": ITEMS_SOURCE_KIND,
            "items": items,
            "node_config": node_config,
        }
        start = definition.start_node
        expansion = start.run_expansion if start is not None else None
        if expansion is not None:
            digest["run_expansion"] = asdict(expansion)
        return RunExpansionBatchQueries(self._job_db).accepted_run_id(
            target, target, ITEMS_SOURCE_KIND, digest, declarations_for(definition)
        )

    def prepare(self, row: dict[str, Any], action: dict[str, Any]) -> dict[str, Any] | None:
        target = str(row["target_workspace_id"])
        batch = self._job_db.get_studio_agent_run_batch_by_created_by(target, self._created_by(row))
        if batch is not None:
            run = self._job_db.get_run(str(batch["run_id"]))
            if run is None or str(run["workspace_id"]) != target:
                raise ConflictError("Confirmed run identity is no longer valid")
            return _result(run, batch)
        context = json.loads(str(row["result_json"] or "{}"))
        expected_id = str(context.get("run_id") or "")
        if expected_id:
            run = self._job_db.get_run(expected_id)
            if run is not None:
                if (
                    str(run["workspace_id"]) != target
                    or str(run["source_kind"]) != ITEMS_SOURCE_KIND
                ):
                    raise ConflictError("Confirmed run identity is no longer valid")
                return _result(run, self._job_db.get_run_batch(expected_id))
        expected_id = self._expected_run_id(target, action)
        bound = self._job_db.bind_studio_agent_action_run(
            str(row["id"]), str(row["claim_token"]), expected_id
        )
        if bound is None:
            raise ConflictError("Action request confirmation lease changed before run creation")
        return None

    def create(self, row: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
        target = str(row["target_workspace_id"])
        items = list(action["items"])
        create = (
            self._run_service.create_run_async
            if action.get("mode") == "async"
            else self._run_service.create_run
        )
        response = create(
            target,
            workflow_key=target,
            items=items,
            created_by=self._created_by(row),
        )
        return _result(response["run"], response.get("batch"))

    def resume(self, row: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
        response = self._run_service.resume_run_batch(
            str(row["target_workspace_id"]), str(action["run_id"])
        )
        return _result(response["run"], response["batch"])

    def resume_result(
        self, target: str, action: dict[str, Any], *, allow_resumed: bool
    ) -> dict[str, Any] | None:
        if has_control_characters(str(action["run_id"])):
            raise NotFoundError("Run expansion not found")
        run = self._job_db.get_run(str(action["run_id"]))
        batch = self._job_db.get_run_batch(str(action["run_id"]))
        if (
            run is None
            or str(run["workspace_id"]) != target
            or batch is None
            or not batch.get("planning_run_id")
        ):
            raise NotFoundError("Run expansion not found")
        spec = json.loads(str(batch["target_spec_json"]))
        artifact = spec.get("planning_artifact") or {}
        items = spec.get("expanded_items") or []
        binding_ok = (
            artifact.get("content_hash") == action["planning_content_hash"]
            and int(batch["items_total"]) == int(action["items_total"])
            and len(items) == int(action["items_total"])
        )
        if not binding_ok:
            raise ConflictError("Run expansion planning content hash or item count changed")
        if (
            batch["status"] == "awaiting_confirmation"
            and spec.get("phase") == "awaiting_confirmation"
        ):
            return None
        if allow_resumed and spec.get("phase") == "feeding":
            return _result(run, batch)
        raise ConflictError("Run expansion is not awaiting confirmation")
