"""Real PostgreSQL CAS races for action-bound node-code drafts (#1636)."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from psycopg import IntegrityError

from server.app.services import versioned_entities
from server.app.services.job_errors import ConflictError
from server.app.services.node_code_action_save import StudioAgentNodeCodeVersions
from server.app.services.node_codes import NodeCodeService

ORIGINAL = "def run(ctx):\n    return 'original'\n"
FIRST = "def run(ctx):\n    return 'first'\n"
SECOND = "def run(ctx):\n    return 'second'\n"


def test_existing_draft_hash_cas_allows_one_concurrent_writer(job_db) -> None:
    workspace_id = str(job_db.create_workspace("code-cas-existing")["id"])
    service = NodeCodeService(job_db)
    original = service.save_draft(
        workspace_id, workspace_id, "node", ORIGINAL, "user:original", expected_draft_hash=None
    )

    def save(code: str, user: str):
        try:
            return NodeCodeService(job_db).save_draft(
                workspace_id,
                workspace_id,
                "node",
                code,
                user,
                expected_draft_hash=original["code_hash"],
            )
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda item: save(*item), [(FIRST, "user:a"), (SECOND, "user:b")]))

    assert sum(item is not None for item in results) == 1
    draft = next(
        row
        for row in service.list_versions(workspace_id, workspace_id, "node")
        if row["status"] == "draft"
    )
    assert draft["code"] in (FIRST, SECOND)
    with pytest.raises(ConflictError):
        service.save_draft(
            workspace_id, workspace_id, "node", FIRST, "user:stale", expected_draft_hash=None
        )


def test_absent_draft_hash_cas_allows_one_concurrent_creator(job_db, monkeypatch) -> None:
    workspace_id = str(job_db.create_workspace("code-cas-absent")["id"])
    barrier = Barrier(2)
    lock_calls = []
    real_lock = versioned_entities.acquire_implementation_publication_lock

    def checked_lock(conn, locked_workspace_id):
        lock_calls.append(locked_workspace_id)
        return real_lock(conn, locked_workspace_id)

    monkeypatch.setattr(versioned_entities, "acquire_implementation_publication_lock", checked_lock)

    def save(code: str):
        barrier.wait()
        try:
            return NodeCodeService(job_db).save_draft(
                workspace_id,
                workspace_id,
                "node",
                code,
                "user:action",
                expected_draft_hash=None,
            )
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, [FIRST, SECOND]))

    assert sum(item is not None for item in results) == 1
    versions = NodeCodeService(job_db).list_versions(workspace_id, workspace_id, "node")
    assert len(versions) == 1
    assert versions[0]["status"] == "draft"
    assert versions[0]["code"] in (FIRST, SECOND)
    assert lock_calls == [workspace_id, workspace_id]


def test_action_acceptance_failure_rolls_back_the_entity_in_one_transaction(
    job_db, monkeypatch
) -> None:
    workspace_id = str(job_db.create_workspace("code-acceptance-rollback")["id"])
    service = StudioAgentNodeCodeVersions(job_db)

    def fail_acceptance(*args, **kwargs):
        raise RuntimeError("acceptance insert failed")

    monkeypatch.setattr(job_db, "record_studio_agent_node_code_acceptance_tx", fail_acceptance)
    with pytest.raises(RuntimeError, match="acceptance insert failed"):
        service.save_action_draft(
            workspace_id,
            "node",
            FIRST,
            "user:owner:studio-agent-action:request-1",
            None,
            None,
            "request-1",
        )

    assert service.list_versions(workspace_id, workspace_id, "node") == []
    assert job_db.get_studio_agent_node_code_acceptance("request-1") is None


@pytest.mark.fresh_schema
def test_action_acceptance_primary_key_foreign_keys_and_workspace_cascade(job_db) -> None:
    workspace_id = str(job_db.create_workspace("code-acceptance-constraints")["id"])
    request, created = job_db.create_studio_agent_action_request(
        target_workspace_id=workspace_id,
        kind="node_code_draft_save",
        requested_by="user-1",
        idempotency_key="acceptance-constraints",
        payload_json=json.dumps({"kind": "node_code_draft_save"}),
        payload_hash="a" * 64,
        ttl_seconds=3600,
    )
    assert created
    service = StudioAgentNodeCodeVersions(job_db)
    saved = service.save_action_draft(
        workspace_id,
        "node",
        FIRST,
        "user:owner:studio-agent-action:request",
        None,
        None,
        request["id"],
    )
    acceptance = job_db.get_studio_agent_node_code_acceptance(request["id"])
    assert acceptance is not None
    assert acceptance["entity_id"] == saved["id"]
    assert json.loads(acceptance["result_json"]) == {
        "node_code_hash": saved["code_hash"],
        "node_code_version": saved["version"],
    }

    with pytest.raises(IntegrityError), job_db.write() as conn:
        job_db.record_studio_agent_node_code_acceptance_tx(
            conn,
            request["id"],
            saved["id"],
            {"node_code_version": saved["version"], "node_code_hash": saved["code_hash"]},
        )
    with pytest.raises(IntegrityError), job_db.write() as conn:
        job_db.record_studio_agent_node_code_acceptance_tx(
            conn,
            "missing-request",
            saved["id"],
            {"node_code_version": 1, "node_code_hash": saved["code_hash"]},
        )

    job_db.delete_workspace(workspace_id)
    assert job_db.get_workspace(workspace_id) is None
    assert job_db.get_studio_agent_node_code_acceptance(request["id"]) is None
