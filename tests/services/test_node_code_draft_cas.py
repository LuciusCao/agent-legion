"""Real PostgreSQL CAS races for action-bound node-code drafts (#1636)."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from server.app.services.job_errors import ConflictError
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


def test_absent_draft_hash_cas_allows_one_concurrent_creator(job_db) -> None:
    workspace_id = str(job_db.create_workspace("code-cas-absent")["id"])

    def save(code: str):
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
