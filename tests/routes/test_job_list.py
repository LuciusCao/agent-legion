from __future__ import annotations

import pytest

from tests.helpers import publish_builtin_revision


def _workspace_with_jobs(client) -> tuple[str, list[str]]:
    job_db = client.app.state.job_db
    workspace = job_db.create_workspace("label-list-routes")
    workspace_id = str(workspace["id"])
    publish_builtin_revision(job_db, workspace_id)
    ids = []
    for source_id in ("first", "second", "third"):
        ids.append(
            str(
                job_db.create_job(
                    workspace_id=workspace_id,
                    workflow_key=workspace_id,
                    source_type="question_id",
                    source_id=source_id,
                    run_id="",
                    title=source_id,
                    node_keys=[],
                )["id"]
            )
        )
    return workspace_id, ids


def test_snapshot_facets_legacy_and_detail_expose_consistent_sorted_labels(client) -> None:
    workspace_id, ids = _workspace_with_jobs(client)
    first, second, third = ids
    job_db = client.app.state.job_db
    actor = job_db.get_user_credentials("admin")
    job_db.add_job_labels(workspace_id, [first], "red", actor=actor)
    job_db.add_job_labels(workspace_id, [first], "Alpha", actor=actor)
    job_db.add_job_labels(workspace_id, [second], "red", actor=actor)
    job_db.add_job_labels(workspace_id, [third], "blue", actor=actor)
    job_db.update_job_status(second, "running")

    snapshot = client.get(
        f"/api/workspaces/{workspace_id}/jobs/snapshot",
        params={"label": "red", "status": "pending", "limit": 20},
    )
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()["total"] == 1
    assert [job["id"] for job in snapshot.json()["jobs"]] == [first]
    assert snapshot.json()["jobs"][0]["labels"] == ["Alpha", "red"]

    facets = client.get(
        f"/api/workspaces/{workspace_id}/jobs/facets",
        params={"label": "red", "status": "pending"},
    )
    assert facets.status_code == 200, facets.text
    assert facets.json()["label_counts"] == {"Alpha": 1, "red": 1, "blue": 1}
    assert facets.json()["status_counts"] == {"pending": 1, "running": 1}

    legacy = client.get(f"/api/workspaces/{workspace_id}/jobs")
    detail = client.get(f"/api/jobs/{first}")
    assert legacy.status_code == 200 and detail.status_code == 200
    legacy_by_id = {job["id"]: job for job in legacy.json()["jobs"]}
    assert legacy_by_id[first]["labels"] == ["Alpha", "red"]
    assert detail.json()["job"]["labels"] == ["Alpha", "red"]
    assert all(job["labels"] == sorted(job["labels"]) for job in legacy.json()["jobs"])


def test_batch_label_write_immediately_invalidates_warm_route_facets(client) -> None:
    workspace_id, ids = _workspace_with_jobs(client)
    first = ids[0]
    facets_url = f"/api/workspaces/{workspace_id}/jobs/facets"
    warm = client.get(facets_url, params={"label": "Batch"})
    assert warm.status_code == 200 and warm.json()["total"] == 0

    added = client.post(
        f"/api/workspaces/{workspace_id}/jobs/batch-add-label",
        json={"job_ids": [first], "label": "Batch"},
    )
    assert added.status_code == 200, added.text
    fresh = client.get(facets_url, params={"label": "Batch"})
    assert fresh.status_code == 200
    assert fresh.json()["total"] == 1
    assert fresh.json()["label_counts"] == {"Batch": 1}


@pytest.mark.parametrize("label", ["", "bad\x00label", "bad\nlabel", "bad\u0085label", "x" * 81])
def test_invalid_label_filter_is_rejected_on_snapshot_and_facets(client, label: str) -> None:
    workspace_id, _ = _workspace_with_jobs(client)
    for endpoint in ("snapshot", "facets"):
        response = client.get(
            f"/api/workspaces/{workspace_id}/jobs/{endpoint}",
            params={"label": label},
        )
        assert response.status_code == 422, (endpoint, label, response.text)
