import json
from pathlib import Path

from server.app.storage_paths import job_node_log_name, resolve_job_dir
from tests.helpers import publish_legacy_intake_revision
from tests.helpers.auth import authenticate_client


def _create_workspace(client, name="default", workspace_key="test"):
    workspace_id = client.post("/api/workspaces", json={"id": workspace_key, "name": name}).json()[
        "workspace"
    ]["id"]
    # The demo workflow no longer declares intake modes (#154); these tests
    # post job-batches, so publish the legacy-intake variant. Its agent nodes
    # carry self-contained execution profiles and need no Agent catalog rows.
    publish_legacy_intake_revision(client.app.state.job_db, workspace_id)
    return workspace_id


def test_get_job_detail_and_artifact_when_enabled(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        created = c.post(
            f"/api/workspaces/{ws_id}/job-batches",
            json={
                "workflow_key": "test",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q003"],
            },
        ).json()
        job_id = created["jobs"][0]["id"]
        artifact = Path(created["jobs"][0]["storage_dir"]) / "question_context.json"
        artifact.write_text('{"question_id":"Q003"}', encoding="utf-8")

        detail = c.get(f"/api/jobs/{job_id}")
        artifact_response = c.get(f"/api/jobs/{job_id}/artifacts/question_context.json")
        traversal = c.get(f"/api/jobs/{job_id}/artifacts/../agent_legion.sqlite")

    assert detail.status_code == 200
    assert detail.json()["job"]["id"] == job_id
    assert artifact_response.status_code == 200
    assert artifact_response.json()["content"] == '{"question_id":"Q003"}'
    assert traversal.status_code == 400


def test_job_detail_includes_pi_run_trace(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        created = c.post(
            f"/api/workspaces/{ws_id}/job-batches",
            json={
                "workflow_key": "test",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q100"],
            },
        ).json()
        job_id = created["jobs"][0]["id"]
        run = app.state.job_db.start_node_run(
            job_id,
            "write_script",
            ["pi", "--mode", "json"],
            "logs/jobs/write_script-events.jsonl",
            run_dir=str(tmp_path / "run-1"),
            session_dir=str(tmp_path / "run-1" / "session"),
        )
        app.state.job_db.finish_node_run(run["id"], "completed", 0, "")

        detail = c.get(f"/api/jobs/{job_id}")

    assert detail.status_code == 200
    body = detail.json()
    runs = body["runs"]
    assert len(runs) == 1
    assert runs[0]["run_dir"] == str(tmp_path / "run-1")
    assert runs[0]["session_dir"] == str(tmp_path / "run-1" / "session")
    assert json.loads(runs[0]["command_json"])[0] == "pi"


def test_job_detail_includes_node_dependencies(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        created = c.post(
            f"/api/workspaces/{ws_id}/job-batches",
            json={
                "workflow_key": "test",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q202"],
            },
        ).json()
        job_id = created["jobs"][0]["id"]
        response = c.get(f"/api/jobs/{job_id}")

    assert response.status_code == 200
    assert all("label" in node for node in response.json()["nodes"])
    nodes = {node["node_key"]: node for node in response.json()["nodes"]}
    assert nodes["publish_content"]["after"] == [
        "review_script",
        "review_questions",
    ]


def test_job_detail_includes_executor_binding_and_kind(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        created = c.post(
            f"/api/workspaces/{ws_id}/job-batches",
            json={
                "workflow_key": "test",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q203"],
            },
        ).json()
        job_id = created["jobs"][0]["id"]
        response = c.get(f"/api/jobs/{job_id}")

    assert response.status_code == 200
    nodes = {node["node_key"]: node for node in response.json()["nodes"]}
    assert nodes["review_script"]["execution_type"] == "agent"
    assert nodes["review_script"]["executor_id"] is None
    assert nodes["review_script"]["executor_kind"] is None
    # #935: the demo agent nodes are self-contained — their Agent identity
    # is the node key (the request row's agent_id), not a route target.
    assert nodes["review_script"]["agent_id"] == "review_script"
    # P-0.5：非 Agent 路由节点投影为常量 code 池。
    assert nodes["publish_content"]["execution_type"] == "code"
    assert nodes["publish_content"]["executor_id"] == "code"
    assert nodes["publish_content"]["executor_kind"] == "code"


def test_delete_job_returns_404_for_unknown_job(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        resp = c.delete("/api/jobs/nonexistent")
    assert resp.status_code == 404


def test_delete_job_rejects_running_job(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        c.post(
            f"/api/workspaces/{ws_id}/job-batches",
            json={
                "workflow_key": "test",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q601"],
            },
        )
        job_id = f"{ws_id}_test_Q601"
        job = app.state.job_db.get_job(job_id)
        storage_dir = resolve_job_dir(job, app.state.settings.jobs_dir)
        storage_dir.mkdir(parents=True, exist_ok=True)
        (storage_dir / "artifact.json").write_text("{}")
        log_dir = app.state.settings.logs_dir / "jobs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{job_id}-intake_knowledge_points.log"
        log_path.write_text("running")
        # Start a node run so _job_has_running_nodes returns True
        app.state.job_db.start_node_run(
            job_id,
            "intake_knowledge_points",
            ["cmd"],
            f"logs/jobs/{job_id}-intake_knowledge_points.log",
        )
        resp = c.delete(f"/api/jobs/{job_id}")
    assert resp.status_code == 400
    assert "running" in resp.json()["detail"].lower()
    assert storage_dir.exists()
    assert (storage_dir / "artifact.json").exists()
    assert log_path.exists()


def test_delete_job_cascades_and_returns_deleted_id(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        c.post(
            f"/api/workspaces/{ws_id}/job-batches",
            json={
                "workflow_key": "test",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q602"],
            },
        )
        job_id = f"{ws_id}_test_Q602"
        job = app.state.job_db.get_job(job_id)
        storage_dir = resolve_job_dir(job, app.state.settings.jobs_dir)
        storage_dir.mkdir(parents=True, exist_ok=True)
        (storage_dir / "artifact.json").write_text("{}")
        log_path = (
            app.state.settings.logs_dir
            / "jobs"
            / job_node_log_name(job_id, "intake_knowledge_points")
        )
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("ok")
        resp = c.delete(f"/api/jobs/{job_id}")
    assert resp.status_code == 200
    assert resp.json()["deleted"] == job_id
    assert not storage_dir.exists()
    assert not log_path.exists()


def test_list_workspace_runs_returns_job_scoped_run_records(tmp_path):
    # #410 review: node-runs validates against NodeRunResponse, so the payload
    # is node_runs columns only; workspace scoping is the query's job (the
    # legacy job join fields live on the job APIs, codex P1 on #427).
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        batch = c.post(
            f"/api/workspaces/{ws_id}/job-batches",
            json={
                "workflow_key": "test",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q001"],
            },
        ).json()
        job_id = batch["jobs"][0]["id"]
        run = app.state.job_db.start_node_run(
            job_id,
            "intake_knowledge_points",
            ["local", "intake_knowledge_points"],
            "logs/jobs/run.log",
        )
        app.state.job_db.finish_node_run(run["id"], "completed", 0, "")

        response = c.get(f"/api/workspaces/{ws_id}/node-runs")

    assert response.status_code == 200
    body = response.json()
    assert len(body["runs"]) == 1
    assert body["runs"][0]["job_id"] == job_id
    # #410 review: node-runs now validates against NodeRunResponse — the
    # projection is node_runs columns only (job fields stay on the job APIs).
    assert "workspace_id" not in body["runs"][0]
    assert "job_title" not in body["runs"][0]
    assert "source_id" not in body["runs"][0]
    assert "source_type" not in body["runs"][0]
    assert body["runs"][0]["node_key"] == "intake_knowledge_points"
    assert body["runs"][0]["status"] == "completed"
    assert body["runs"][0]["skill_version"] == ""


def test_list_workspace_runs_filters_by_status_and_node(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        batch = c.post(
            f"/api/workspaces/{ws_id}/job-batches",
            json={
                "workflow_key": "test",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q001"],
            },
        ).json()
        job_id = batch["jobs"][0]["id"]
        run1 = app.state.job_db.start_node_run(
            job_id, "intake_knowledge_points", ["local"], "logs/a.log"
        )
        app.state.job_db.finish_node_run(run1["id"], "completed", 0, "")
        run2 = app.state.job_db.start_node_run(job_id, "publish_content", ["local"], "logs/b.log")
        app.state.job_db.finish_node_run(run2["id"], "failed", 1, "boom")

        response = c.get(
            f"/api/workspaces/{ws_id}/node-runs?status=failed&node_key=publish_content"
        )

    assert response.status_code == 200
    runs = response.json()["runs"]
    assert len(runs) == 1
    assert runs[0]["node_key"] == "publish_content"
    assert runs[0]["status"] == "failed"
    assert runs[0]["error_message"] == "boom"


def test_get_workspace_dag_returns_node_status_counts(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = c.post(
            "/api/workspaces",
            json={"id": "reading_dag", "name": "Reading DAG"},
        ).json()["workspace"]["id"]
        publish_legacy_intake_revision(c.app.state.job_db, ws_id)
        c.post(
            f"/api/workspaces/{ws_id}/job-batches",
            json={
                "workflow_key": ws_id,
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q001", "Q002"],
            },
        )
        response = c.get(f"/api/workspaces/{ws_id}/dag")

    assert response.status_code == 200
    body = response.json()
    assert body["workflow"]["key"] == ws_id
    assert all("label" in node for node in body["nodes"])
    fetch_node = next(
        (node for node in body["nodes"] if node["key"] == "intake_knowledge_points"), None
    )
    assert fetch_node is not None
    assert fetch_node["status_counts"]["pending"] == 2


def test_get_artifact_returns_404(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        # Job not found
        resp = c.get("/api/jobs/nonexistent/artifacts/test.json")
    assert resp.status_code == 404


def test_get_job_run_log_returns_redacted_tail(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    app.state.settings.config["secret_token"] = "leaked-token"
    log_dir = app.state.settings.logs_dir / "jobs"
    log_dir.mkdir(parents=True, exist_ok=True)

    with authenticate_client(TestClient(app)) as c:
        c.post(
            "/api/workspaces",
            json={"id": "test", "name": "Test"},
        )
        publish_legacy_intake_revision(c.app.state.job_db, "test")
        c.post(
            "/api/workspaces/test/job-batches",
            json={
                "workflow_key": "test",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q1"],
            },
        )
        job_id = "test_test_Q1"
        log_path = log_dir / f"{job_id}-intake_knowledge_points.log"
        log_path.write_text("start\nleaked-token\nend\n", encoding="utf-8")
        run = app.state.job_db.start_node_run(
            job_id,
            "intake_knowledge_points",
            ["cmd"],
            f"logs/jobs/{job_id}-intake_knowledge_points.log",
        )

        resp = c.get(f"/api/jobs/{job_id}/runs/{run['id']}/log")

    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] == run["id"]
    assert "leaked-token" not in body["log"]
    assert "<redacted>" in body["log"]
    assert "end" in body["log"]
    assert "truncated" in body


def test_get_job_run_log_returns_404_for_missing_run(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        c.post(
            "/api/workspaces",
            json={"id": "test", "name": "Test"},
        )
        publish_legacy_intake_revision(c.app.state.job_db, "test")
        c.post(
            "/api/workspaces/test/job-batches",
            json={
                "workflow_key": "test",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q1"],
            },
        )
        job_id = "test_test_Q1"
        resp = c.get(f"/api/jobs/{job_id}/runs/999999/log")
    assert resp.status_code == 404


def test_get_job_run_log_rejects_escape(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        c.post(
            "/api/workspaces",
            json={"id": "test", "name": "Test"},
        )
        publish_legacy_intake_revision(c.app.state.job_db, "test")
        c.post(
            "/api/workspaces/test/job-batches",
            json={
                "workflow_key": "test",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q1"],
            },
        )
        job_id = "test_test_Q1"
        run = app.state.job_db.start_node_run(
            job_id, "intake_knowledge_points", ["cmd"], "../escape.log"
        )
        resp = c.get(f"/api/jobs/{job_id}/runs/{run['id']}/log")
    assert resp.status_code == 400
    assert "Invalid log path" in resp.json()["detail"]


def test_reject_invalid_job_subpath(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        # Job not found
        resp = c.get("/api/jobs/nonexistent/invalid/path")
    assert resp.status_code == 404


def test_job_detail_includes_node_inputs_outputs(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)

    with authenticate_client(TestClient(app)) as c:
        c.post(
            "/api/workspaces",
            json={"id": "ws", "name": "WS"},
        )
        publish_legacy_intake_revision(c.app.state.job_db, "ws")
        batch = c.post(
            "/api/workspaces/ws/job-batches",
            json={
                "workflow_key": "ws",
                "entity": "question",
                "source_kind": "direct_ids",
                "knowledge_point_ids": ["Q1"],
            },
        ).json()
        job_id = batch["jobs"][0]["id"]
        response = c.get(f"/api/jobs/{job_id}")

    assert response.status_code == 200
    body = response.json()
    for node in body["nodes"]:
        assert "inputs" in node
        assert "outputs" in node
        assert isinstance(node["inputs"], list)
        assert isinstance(node["outputs"], list)


def test_list_workspace_runs_rejects_empty_string_filters(tmp_path):
    """#735 review P2 簇面清扫：node-runs 与 jobs 列表同一约定——可选过滤
    参数（status/node_key/job_id/skill）的空串形态是调用错误 → 422，不被
    查询层的 `if val` 吞成「不过滤」；参数缺席才是不筛选。"""
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c)
        for param in ("status", "node_key", "job_id", "skill"):
            response = c.get(f"/api/workspaces/{ws_id}/node-runs?{param}=")
            assert response.status_code == 422, (param, response.text)
        assert c.get(f"/api/workspaces/{ws_id}/node-runs").status_code == 200
