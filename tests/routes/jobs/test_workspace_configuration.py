from tests.helpers.auth import authenticate_client


def _create_workspace(client, name="default", workspace_key="education_video_problems_generation"):
    return client.post(
        "/api/workspaces",
        json={"id": workspace_key, "name": name},
    ).json()["workspace"]["id"]


def test_workspace_configuration_saves_all_sections_atomically(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c, "default", "education_video_problems_generation")
        response = c.put(
            f"/api/workspaces/{ws_id}/configuration",
            json={
                "name": "Updated Workspace",
                "description": "Atomic settings",
                "settings": {
                    "previewHidden": ["questions.json"],
                },
                "node_limits": [
                    {
                        "node_key": "publish_content",
                        "concurrency_limit": 3,
                    },
                ],
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["workspace"]["name"] == "Updated Workspace"
    assert body["settings"]["previewHidden"] == ["questions.json"]
    assert "entityType" not in body["settings"]
    assert "default_entity" not in body["workspace"]
    # P-0.5：execution_configuration 只剩 node_limits（allocations/bindings 已退役）。
    assert body["execution_configuration"]["node_limits"] == [
        {
            "node_key": "publish_content",
            "concurrency_limit": 3,
        },
    ]


def test_workspace_configuration_rejects_invalid_node_limit_without_partial_update(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c, "rollback", "education_video_problems_generation")

        # Establish a known good configuration first.
        c.put(
            f"/api/workspaces/{ws_id}/configuration",
            json={
                "name": "Rollback Test",
                "settings": {},
                "node_limits": [
                    {
                        "node_key": "publish_content",
                        "concurrency_limit": 2,
                    },
                ],
            },
        )
        original_limits = app.state.job_db.get_workspace_node_limits(ws_id)

        response = c.put(
            f"/api/workspaces/{ws_id}/configuration",
            json={
                "name": "Must Roll Back",
                "settings": {},
                "node_limits": [
                    {
                        "node_key": "unknown_node",
                        "concurrency_limit": 1,
                    },
                ],
            },
        )
        persisted = c.get(f"/api/workspaces/{ws_id}").json()["workspace"]

    assert response.status_code == 400
    # The invalid PUT must not change the workspace or its node limits.
    assert persisted["name"] == "Rollback Test"
    assert app.state.job_db.get_workspace_node_limits(ws_id) == original_limits


def test_workspace_execution_configuration_lifecycle(tmp_path):
    """P-0.5: GET returns node limits only; a PUT echoing the GET round-trips."""
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c, "lifecycle", "education_video_problems_generation")
        saved = c.put(
            f"/api/workspaces/{ws_id}/configuration",
            json={
                "settings": {},
                "node_limits": [
                    {
                        "node_key": "publish_content",
                        "concurrency_limit": 2,
                    },
                ],
            },
        )
        assert saved.status_code == 200

        loaded = c.get(f"/api/workspaces/{ws_id}/execution-configuration")
        assert loaded.status_code == 200
        config = loaded.json()
        assert config["node_limits"] == [
            {
                "node_key": "publish_content",
                "concurrency_limit": 2,
            }
        ]
        assert "allocations" not in config
        assert "bindings" not in config

        # The frontend saves by echoing back what GET returned.
        echoed = c.put(
            f"/api/workspaces/{ws_id}/configuration",
            json={
                "settings": {},
                "node_limits": config["node_limits"],
            },
        )
        assert echoed.status_code == 200

    assert app.state.job_db.get_workspace_node_limits(ws_id) == [
        # #211 M2: the stored rows key on (workspace_id, node_key) only.
        {"node_key": "publish_content", "concurrency_limit": 2}
    ]


def test_workspace_configuration_agent_capacity_round_trip(tmp_path):
    from fastapi.testclient import TestClient

    from server.app.main import create_app

    app = create_app(data_dir=tmp_path, start_worker=False)
    with authenticate_client(TestClient(app)) as c:
        ws_id = _create_workspace(c, "capacity", "education_video_problems_generation")
        saved = c.put(
            f"/api/workspaces/{ws_id}/configuration",
            json={
                "settings": {},
                "node_limits": [],
                "agent_capacity": 7,
            },
        )
        assert saved.status_code == 200
        assert saved.json()["agent_capacity"] == 7

        loaded = c.get(f"/api/workspaces/{ws_id}/execution-configuration")
        assert loaded.status_code == 200
        assert loaded.json()["agent_capacity"] == 7

        # Omitting agent_capacity leaves the saved value unchanged.
        omitted = c.put(
            f"/api/workspaces/{ws_id}/configuration",
            json={
                "settings": {},
                "node_limits": [],
            },
        )
        assert omitted.status_code == 200
        assert omitted.json()["agent_capacity"] == 7

        invalid = c.put(
            f"/api/workspaces/{ws_id}/configuration",
            json={
                "settings": {},
                "node_limits": [],
                "agent_capacity": 0,
            },
        )
        assert invalid.status_code == 422


def _settings_put(client, ws_id: str, settings: dict) -> object:
    """PUT /configuration with only the settings blob (no other sections)."""
    return client.put(
        f"/api/workspaces/{ws_id}/configuration",
        json={"settings": settings, "node_limits": []},
    )


def test_put_configuration_without_workflow_key_succeeds(client_factory):
    """#211 Phase 2 第二批：settings blob 无 workflowKey 不再 422。"""
    with client_factory() as c:
        ws_id = _create_workspace(c, "no-key")
        response = _settings_put(c, ws_id, {"previewHidden": []})

    assert response.status_code == 200, response.text
    assert response.json()["settings"] == {"previewHidden": []}


def test_put_configuration_rejects_retired_workflow_key(client_factory):
    """#211 M3: workflowKey left the settings blob contract (extra=forbid) —
    a client still sending it, matching or not, gets 422."""
    with client_factory() as c:
        ws_id = _create_workspace(c, "with-key")
        matching = _settings_put(c, ws_id, {"workflowKey": ws_id})
        other = _settings_put(c, ws_id, {"workflowKey": "some_other"})
        fetched = c.get(f"/api/workspaces/{ws_id}/settings").json()["settings"]

    assert matching.status_code == 422, matching.text
    assert other.status_code == 422, other.text
    assert "workflowKey" not in fetched


def test_put_configuration_rejects_retired_default_entity_fields(client_factory):
    with client_factory() as c:
        ws_id = _create_workspace(c, "retired-entity")
        before = c.get(f"/api/workspaces/{ws_id}/settings").json()["settings"]
        for legacy_field in ("entityType", "default_entity"):
            response = _settings_put(c, ws_id, {legacy_field: "video"})
            assert response.status_code == 422, response.text
            assert response.json()["detail"][0]["type"] == "extra_forbidden"
            assert response.json()["detail"][0]["loc"] == ["body", "settings", legacy_field]
        after = c.get(f"/api/workspaces/{ws_id}/settings").json()["settings"]

    assert after == before
    assert "entityType" not in after


def test_put_configuration_old_snapshot_round_trip_keeps_stored_fields(client_factory):
    """客户端快照往返（带 previewHidden）完整保留服务端状态。"""
    with client_factory() as c:
        ws_id = _create_workspace(c, "old-snapshot")
        # 先用 PATCH section 建立已存的 previewHidden。
        patched = c.patch(
            f"/api/workspaces/{ws_id}/settings/preview",
            json={"previewHidden": ["questions.json"]},
        )
        assert patched.status_code == 200

        # 模拟客户端：GET 快照（previewHidden）原样 PUT 回。
        snapshot = c.get(f"/api/workspaces/{ws_id}/settings").json()["settings"]
        legacy_put = _settings_put(
            c,
            ws_id,
            {
                "previewHidden": snapshot["previewHidden"],
            },
        )
        fetched = c.get(f"/api/workspaces/{ws_id}/settings")

    assert legacy_put.status_code == 200, legacy_put.text
    assert fetched.json()["settings"]["previewHidden"] == ["questions.json"]
    assert "entityType" not in fetched.json()["settings"]
