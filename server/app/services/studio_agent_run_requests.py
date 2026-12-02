"""Run binding and crash-safe identity recovery for Studio Agent requests."""

from __future__ import annotations

import json
from typing import Any

from server.app.jobs.queries.studio_agent_run_acceptances import resume_studio_agent_run_batch
from server.app.services.job_errors import ConflictError, NotFoundError
from server.app.services.studio_agent_cross_workspace_reads import has_control_characters
from server.app.services.studio_agent_run_preflight import preflight_run_submission


def _result(run: dict[str, Any], batch: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "run_id": str(run["id"]),
        "run_status": str(run["status"]),
        "batch_status": str(batch["status"]) if batch is not None else None,
        "items_total": int(batch["items_total"]) if batch is not None else None,
    }


class UnknownRunAcceptanceError(ConflictError):
    pass


class StudioAgentRunRequests:
    def __init__(self, job_db: Any, run_service: Any) -> None:
        self._job_db = job_db
        self._run_service = run_service

    @staticmethod
    def _created_by(row: dict[str, Any]) -> str:
        return f"user:{row['confirmed_by']}:studio-agent-action:{row['id']}"

    def recover(self, row: dict[str, Any]) -> dict[str, Any] | None:
        target = str(row["target_workspace_id"])
        batches = self._job_db.get_studio_agent_run_batches_by_created_by(
            target, self._created_by(row)
        )
        if len(batches) > 1:
            raise UnknownRunAcceptanceError(
                "Run acceptance identity is ambiguous; refusing to choose a batch"
            )
        if batches:
            batch = batches[0]
            run = self._job_db.get_run(str(batch["run_id"]))
            if run is None or str(run["workspace_id"]) != target:
                raise ConflictError("Confirmed run identity is no longer valid")
            return _result(run, batch)
        runs = self._job_db.get_studio_agent_runs_by_created_by(target, self._created_by(row))
        if len(runs) > 1:
            raise ConflictError("Confirmed run identity is ambiguous")
        if runs:
            run = runs[0]
            if str(run["workspace_id"]) != target:
                raise ConflictError("Confirmed run identity is no longer valid")
            return _result(run, self._job_db.get_run_batch(str(run["id"])))
        context = json.loads(str(row["result_json"] or "{}"))
        if context.get("accepting"):
            raise UnknownRunAcceptanceError(
                "Run acceptance outcome is unknown; refusing to derive another identity"
            )
        return None

    def preflight(self, row: dict[str, Any], action: dict[str, Any]) -> None:
        preflight_run_submission(self._run_service, str(row["target_workspace_id"]), action)

    def mark_accepting(self, row: dict[str, Any]) -> None:
        marked = self._job_db.mark_studio_agent_action_accepting(
            str(row["id"]), str(row["claim_token"])
        )
        if marked is None:
            raise ConflictError("Action request confirmation lease changed before run creation")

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
        resumed = resume_studio_agent_run_batch(self._job_db, str(row["target_workspace_id"]), str(action["run_id"]))  # fmt: skip
        if resumed is None:
            raise ConflictError("Run expansion is not awaiting confirmation")
        return _result(*resumed)

    def recover_resume(self, target: str, action: dict[str, Any]) -> dict[str, Any] | None:
        if has_control_characters(str(action["run_id"])):
            raise NotFoundError("Run expansion not found")
        run = self._job_db.get_run(str(action["run_id"]))
        batch = self._job_db.get_run_batch(str(action["run_id"]))
        if run is None or str(run["workspace_id"]) != target or batch is None:
            raise NotFoundError("Run expansion not found")
        phase = json.loads(str(batch["target_spec_json"])).get("phase")
        if phase == "awaiting_confirmation":
            return None
        if phase != "feeding":
            raise ConflictError("Run expansion is not awaiting confirmation")
        return self.resume_result(target, action, allow_resumed=True)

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
