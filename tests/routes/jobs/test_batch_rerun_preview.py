from tests.helpers import publish_legacy_intake_revision
from tests.helpers.auth import authenticate_client


def _create_workspace(client, name="default", workspace_key="test"):
    workspace_id = client.post("/api/workspaces", json={"id": workspace_key, "name": name}).json()[
        "workspace"
    ]["id"]
    # The demo workflow no longer declares intake modes (#154); these tests
    # post job-batches, so publish the legacy-intake variant.
    publish_legacy_intake_revision(client.app.state.job_db, workspace_id)
    return workspace_id


def _create_failed_job(client, app, ws_id: str, question_id: str) -> str:
    created = client.post(
        f"/api/workspaces/{ws_id}/job-batches",
        json={
            "workflow_key": "test",
            "entity": "question",
            "source_kind": "direct_ids",
            "knowledge_point_ids": [question_id],
        },
    ).json()
    job_id = created["jobs"][0]["id"]
    app.state.job_db.update_job_status(job_id, "failed", "boom")
    return job_id


def _fail_node_run(app, job_id: str, node_key: str, category: str, detail: str) -> None:
    job_db = app.state.job_db
    run = job_db.start_node_run(job_id, node_key, ["cmd"], f"logs/jobs/{job_id}-{node_key}.log")
    assert run is not None
    with job_db.connect() as conn:
        conn.execute(
            "update node_runs set status='failed', error_message='boom',"
            " failure_category=%s, failure_detail=%s, finished_at=current_timestamp"
            " where id=%s",
            (category, detail, run["id"]),
        )
        conn.execute(
            "update job_nodes set status='failed', error_message='boom'"
            " where job_id=%s and node_key=%s",
            (job_id, node_key),
        )
        conn.execute("update jobs set status='failed' where id=%s", (job_id,))
        conn.execute("commit")


def test_batch_rerun_preview_node_mode_counts_eligible(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        job_a = _create_failed_job(c, app, ws_id, "Q801")
        job_b = _create_failed_job(c, app, ws_id, "Q802")

        response = c.post(
            f"/api/workspaces/{ws_id}/jobs/batch-rerun/preview",
            json={"filter": {"status": "failed"}, "node_key": "intake_knowledge_points"},
        )
        missing = c.post(
            f"/api/workspaces/{ws_id}/jobs/batch-rerun/preview",
            json={"filter": {"status": "failed"}, "node_key": "no_such_node"},
        )
        after = c.get(f"/api/jobs/{job_a}").json()

    assert response.status_code == 200
    assert response.json()["total_count"] == 2
    assert response.json()["eligible_count"] == 2
    assert {plan["job_id"]: plan["planned_targets"] for plan in response.json()["plans"]} == {
        job_a: ["intake_knowledge_points"],
        job_b: ["intake_knowledge_points"],
    }
    assert missing.json()["total_count"] == 2
    assert missing.json()["eligible_count"] == 0
    assert {plan["job_id"]: plan["planned_targets"] for plan in missing.json()["plans"]} == {
        job_a: [],
        job_b: [],
    }
    # 只读端点：job 状态不被改动。
    assert after["job"]["status"] == "failed"
    assert job_b != job_a


def test_batch_rerun_preview_from_failed_node_skips_non_failed(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        failed_job = _create_failed_job(c, app, ws_id, "Q803")
        app.state.job_db.update_job_node(failed_job, "write_script", status="failed")
        created = c.post(
            f"/api/workspaces/{ws_id}/job-batches",
            json={
                "workflow_key": "test",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q804"],
            },
        ).json()
        pending_job = created["jobs"][0]["id"]

        response = c.post(
            f"/api/workspaces/{ws_id}/jobs/batch-rerun/preview",
            json={"job_ids": [failed_job, pending_job], "from_failed_node": True},
        )

    assert response.status_code == 200
    assert response.json() == {
        "total_count": 2,
        "eligible_count": 1,
        "plans": [
            {"job_id": failed_job, "planned_targets": ["write_script"]},
            {"job_id": pending_job, "planned_targets": []},
        ],
    }


def test_batch_rerun_preview_failure_category_counts_matching(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        technical_job = _create_failed_job(c, app, ws_id, "Q805")
        _fail_node_run(app, technical_job, "review_script", "technical", "model_error")
        business_job = _create_failed_job(c, app, ws_id, "Q806")
        _fail_node_run(app, business_job, "write_script", "business", "empty_content")

        response = c.post(
            f"/api/workspaces/{ws_id}/jobs/batch-rerun/preview",
            json={"filter": {"status": "failed"}, "failure_category": "technical"},
        )

    assert response.status_code == 200
    assert response.json()["total_count"] == 2
    assert response.json()["eligible_count"] == 1
    assert {plan["job_id"]: plan["planned_targets"] for plan in response.json()["plans"]} == {
        technical_job: ["review_script"],
        business_job: [],
    }


def test_batch_rerun_preview_validates_mode(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        no_mode = c.post(
            f"/api/workspaces/{ws_id}/jobs/batch-rerun/preview",
            json={"job_ids": ["any"]},
        )
        combined = c.post(
            f"/api/workspaces/{ws_id}/jobs/batch-rerun/preview",
            json={
                "job_ids": ["any"],
                "node_key": "intake_knowledge_points",
                "failure_category": "technical",
            },
        )
        misplaced_strategy = c.post(
            f"/api/workspaces/{ws_id}/jobs/batch-rerun/preview",
            json={"job_ids": ["any"], "from_failed_node": True, "strategy": "rerun_self"},
        )

    assert no_mode.status_code == 422
    assert combined.status_code == 422
    assert misplaced_strategy.status_code == 422
