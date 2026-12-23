from __future__ import annotations

import json

from server.app.events.aggregator import build_job_patch_batch_payload
from server.app.jobs.queries.job_filtering import JobListFilter
from server.app.services.job_list_queries import JobListQueryService
from server.app.services.job_patch_queries import JobPatchQueryService
from tests.helpers import publish_builtin_revision


def test_sorted_labels_are_shared_by_snapshot_legacy_detail_and_sse(job_db, settings) -> None:
    workspace = job_db.create_workspace("label-projections")
    workspace_id = str(workspace["id"])
    publish_builtin_revision(job_db, workspace_id)
    job_id = str(
        job_db.create_job(
            workspace_id=workspace_id,
            workflow_key=workspace_id,
            source_type="question_id",
            source_id="one",
            run_id="",
            title="one",
            node_keys=[],
        )["id"]
    )
    actor = job_db.create_user("label-projection-admin", password_hash=None, role="admin")
    for label in ("zeta", "Alpha", "batch"):
        job_db.add_job_labels(workspace_id, [job_id], label, actor=actor)
    expected = ["Alpha", "batch", "zeta"]
    _, expected_details = job_db.list_job_label_projection(workspace_id, [job_id])

    patch_queries = JobPatchQueryService(job_db, settings)
    list_queries = JobListQueryService(job_db, settings)
    snapshot = list_queries.page(workspace_id, JobListFilter(), limit=10)
    legacy = patch_queries.list_jobs(workspace_id)
    detail = patch_queries.detail(job_id)
    patches = patch_queries.list_patch_summaries(workspace_id, [job_id])
    sse = json.loads(
        build_job_patch_batch_payload(
            workspace_id=workspace_id,
            revision=1,
            stats={},
            jobs=patches,
            deleted_job_ids=[],
        )
    )

    assert snapshot["jobs"][0]["labels"] == expected
    assert legacy[0]["labels"] == expected
    assert detail["job"]["labels"] == expected
    assert patches[0]["labels"] == expected
    assert sse["jobs"][0]["labels"] == expected
    for projection in (
        snapshot["jobs"][0],
        legacy[0],
        detail["job"],
        patches[0],
        sse["jobs"][0],
    ):
        assert projection["label_details"] == expected_details[job_id]
        assert {item["name"] for item in projection["label_details"]} == set(expected)
        assert all(item["id"] and item["color"] for item in projection["label_details"])
