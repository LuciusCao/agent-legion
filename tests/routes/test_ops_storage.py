from __future__ import annotations


def _snapshot() -> dict:
    return {
        "deployment": "docker_desktop",
        "storage_backend": "seaweedfs",
        "host_metrics_applicable": True,
        "collector_up": True,
        "host_collector_up": True,
        "container_collector_up": True,
        "seaweedfs_collector_up": True,
        "sample_age_seconds": 1.0,
        "sampled_at": "2026-12-26T00:00:00+00:00",
        "host_filesystem_available_bytes": 100,
        "container_filesystem_available_bytes": 200,
        "docker_disk_image_allocated_bytes": 300,
        "docker_disk_image_logical_bytes": 400,
        "seaweedfs_volumes": [
            {
                "volume_id": 1,
                "replica": 0,
                "size_bytes": 500,
                "deleted_bytes": 50,
                "compact_revision": 2,
            }
        ],
        "storage_guard_state": "warning",
        "storage_warning_available_bytes": 100,
        "storage_hard_available_bytes": 50,
        "storage_resume_available_bytes": 150,
        "alerts": [{"kind": "host_filesystem_low", "severity": "warning"}],
        "host_path": "/private/home/Docker.raw",
        "master_url": "https://user:password@master.example.com/?X-Amz-Signature=secret",
    }


def test_ops_storage_admin_response_is_allowlisted(client, monkeypatch) -> None:
    monkeypatch.setattr(
        "server.app.services.ops_metrics.storage.StorageMetricsService.snapshot",
        lambda _: _snapshot(),
    )
    response = client.get("/api/ops/storage")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["host_filesystem_available_bytes"] == 100
    assert body["container_filesystem_available_bytes"] == 200
    assert body["docker_disk_image_allocated_bytes"] == 300
    assert body["seaweedfs_volumes"][0]["deleted_bytes"] == 50
    assert body["storage_guard_state"] == "warning"
    assert "host_path" not in body
    assert "master_url" not in body
    assert "/private/home" not in response.text
    assert "X-Amz-Signature" not in response.text


def test_ops_storage_requires_authentication(anon_client) -> None:
    assert anon_client.get("/api/ops/storage").status_code == 401


def test_ops_storage_rejects_non_admin(client, monkeypatch) -> None:
    monkeypatch.setattr(
        "server.app.services.ops_metrics.storage.StorageMetricsService.snapshot",
        lambda _: _snapshot(),
    )
    created = client.post(
        "/api/users",
        json={"username": "ops_storage_member", "password": "member-password"},
    )
    assert created.status_code == 201, created.text
    member = client.__class__(client.app)
    login = member.post(
        "/api/auth/login",
        json={"username": "ops_storage_member", "password": "member-password"},
    )
    assert login.status_code == 200, login.text
    member.headers["x-agent-legion-request"] = "1"
    assert member.get("/api/ops/storage").status_code == 403
