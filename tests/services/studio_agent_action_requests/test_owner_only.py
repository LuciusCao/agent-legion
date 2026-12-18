"""Every action kind requires its request owner for confirmation writes."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from pydantic import TypeAdapter

from server.app.routes.studio_agent_action_request_contracts import StudioAgentAction
from server.app.services.job_errors import NotFoundError
from server.app.services.studio_agent_action_requests import (
    StudioAgentActionRequestForbiddenError,
    StudioAgentActionRequestsService,
    _payload_hash,
)

pytestmark = pytest.mark.no_db

_TARGET = "owner-target"
_SOURCE = "owner-source"
_ACTIONS = [
    {
        "kind": "release_manifest_update",
        "artifact_names": ["result.json"],
        "expected_revision": 0,
        "expected_manifest_hash": "a" * 64,
    },
    {
        "kind": "release_package_create",
        "job_ids": ["job-1"],
        "expected_release_manifest_revision": 0,
        "expected_release_manifest_hash": "b" * 64,
    },
    {
        "kind": "package_share_create",
        "source_workspace_id": _SOURCE,
        "source_package_id": 1,
        "expected_package_manifest_hash": "c" * 64,
    },
    {
        "kind": "run_create",
        "items": [{"type": "material", "material_id": "material-1"}],
    },
    {
        "kind": "run_expansion_resume",
        "run_id": "run-1",
        "planning_content_hash": "d" * 64,
        "items_total": 1,
    },
    {
        "kind": "workflow_draft_save",
        "definition_yaml": "key: flow",
        "expected_base_generation": 0,
    },
    {
        "kind": "node_code_draft_save",
        "node_key": "node-1",
        "code": "def run(ctx):\n    return {}\n",
    },
    {
        "kind": "node_prompt_save",
        "node_key": "node-1",
        "prompt": "prompt",
        "expected_base_generation": 0,
    },
    {
        "kind": "skill_version_save",
        "skill_key": f"{_TARGET}/skill",
        "files": [{"path": "SKILL.md", "content": "# Skill"}],
        "new_tag": "v1",
        "message": "save",
        "expected_head": "e" * 40,
    },
    {
        "kind": "shared_materials_save",
        "files": [{"path": "map.json", "content": "{}"}],
        "expected_snapshot_hash": "f" * 64,
        "expected_snapshot_generation": 0,
    },
]


class _FakeDb:
    def __init__(self, row: dict, *, workspace_role: str = "editor") -> None:
        self.row = row
        self.workspace_role = workspace_role
        self.mutations: list[str] = []

    def get_workspace(self, workspace_id: str):
        return {"id": workspace_id} if workspace_id in {_TARGET, _SOURCE} else None

    def get_workspace_role(self, workspace_id: str, user_id: str):
        return self.workspace_role

    def get_studio_agent_action_request(self, request_id: str):
        return dict(self.row) if request_id == self.row["id"] else None

    def claim_studio_agent_action_request(self, request_id: str, **kwargs):
        self.mutations.append("claim")
        if self.row["status"] == "confirmed":
            return "replayed", dict(self.row)
        return "conflict", dict(self.row)

    def cancel_studio_agent_action_request(self, request_id: str, **kwargs):
        self.mutations.append("cancel")
        return {**self.row, "status": "cancelled", "version": self.row["version"] + 1}


def _row(action: dict, *, status: str = "pending") -> dict:
    digest = _payload_hash(_TARGET, action)
    return {
        "id": f"request-{action['kind']}",
        "target_workspace_id": _TARGET,
        "kind": action["kind"],
        "requested_by": "owner",
        "payload_json": json.dumps(action, sort_keys=True, separators=(",", ":")),
        "payload_hash": digest,
        "status": status,
        "version": 2 if status == "confirmed" else 1,
        "confirmed_by": "owner" if status == "confirmed" else "",
        "confirmation_key": "confirmation-key" if status == "confirmed" else "",
        "result_json": "{}",
        "created_at": None,
        "expires_at": None,
        "resolved_at": None,
    }


def _service(job_db, settings) -> StudioAgentActionRequestsService:
    return StudioAgentActionRequestsService(
        job_db,
        None,
        None,
        None,
        TypeAdapter(StudioAgentAction).validate_python,
        settings,
    )


def _confirm_payload(row: dict) -> SimpleNamespace:
    return SimpleNamespace(
        expected_payload_hash=row["payload_hash"],
        expected_version=row["version"],
        confirmation_key="confirmation-key",
    )


def _cancel_payload(row: dict) -> SimpleNamespace:
    return SimpleNamespace(
        expected_payload_hash=row["payload_hash"],
        expected_version=row["version"],
    )


@pytest.mark.parametrize("operation", ["confirm", "replay", "cancel"])
@pytest.mark.parametrize("action", _ACTIONS, ids=lambda action: action["kind"])
def test_non_owner_confirm_replay_and_cancel_are_not_found_for_every_kind(
    settings, action: dict, operation: str
) -> None:
    row = _row(action, status="confirmed" if operation == "replay" else "pending")
    job_db = _FakeDb(row)
    service = _service(job_db, settings)
    non_owner = {"id": "other-admin", "role": "admin"}

    with pytest.raises(NotFoundError, match="Action request not found"):
        if operation == "cancel":
            service.cancel(row["id"], _cancel_payload(row), non_owner)
        else:
            service.confirm(row["id"], _confirm_payload(row), non_owner)

    assert job_db.mutations == []


@pytest.mark.parametrize("action", _ACTIONS, ids=lambda action: action["kind"])
def test_owner_confirmed_replay_remains_valid_for_every_kind(settings, action: dict) -> None:
    row = _row(action, status="confirmed")
    job_db = _FakeDb(row)
    service = _service(job_db, settings)

    replayed = service.confirm(row["id"], _confirm_payload(row), {"id": "owner", "role": "admin"})

    assert replayed["id"] == row["id"]
    assert replayed["status"] == "confirmed"
    assert replayed["confirmation_key"] == "confirmation-key"
    assert job_db.mutations == ["claim"]


def test_owner_with_only_viewer_role_still_cannot_confirm_or_cancel(settings) -> None:
    row = _row(_ACTIONS[0])
    job_db = _FakeDb(row, workspace_role="viewer")
    service = _service(job_db, settings)
    owner = {"id": "owner", "role": "member"}

    with pytest.raises(StudioAgentActionRequestForbiddenError):
        service.confirm(row["id"], _confirm_payload(row), owner)
    with pytest.raises(StudioAgentActionRequestForbiddenError):
        service.cancel(row["id"], _cancel_payload(row), owner)

    assert job_db.mutations == []
