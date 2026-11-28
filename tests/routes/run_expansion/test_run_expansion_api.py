from __future__ import annotations

from server.app.services.run_batch_feeder import RunBatchFeeder
from tests.fakes.storage import FakeObjectStorage
from tests.services.run_expansion.helpers import (
    complete_planning_with_items,
    drain_feeder,
    manifest_item,
    publish_expansion_workflow,
    seed_share,
)


def test_expansion_http_preview_resume_lineage_and_hidden_planning(client, monkeypatch) -> None:
    job_db = client.app.state.job_db
    settings = client.app.state.settings
    monkeypatch.setattr(settings.executor_runtime.workflows, "custom_nodes_enabled", True)
    storage = FakeObjectStorage()
    client.app.state.materials_service.storage = storage
    receipt, jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id="route-exp-source",
        target_workspace_id="route-exp-target",
    )
    publish_expansion_workflow(job_db, "route-exp-target")

    accepted = client.post(
        "/api/workspaces/route-exp-target/runs",
        json={"items": [manifest_item(receipt, jobs)]},
    )
    assert accepted.status_code == 202, accepted.text
    run_id = accepted.json()["run"]["id"]
    assert accepted.json()["batch"]["status"] == "planning"
    batch = job_db.get_run_batch(run_id)
    complete_planning_with_items(
        job_db,
        settings,
        batch,
        [
            {"source_job_id": str(job["id"]), "params": {"variant": f"v-{index}"}}
            for job in jobs
            for index in range(3)
        ],
    )
    feeder = RunBatchFeeder(job_db, settings, materials_service=client.app.state.materials_service)
    assert feeder.consume_once() is True

    first = client.get(f"/api/workspaces/route-exp-target/runs/{run_id}/items?limit=4")
    assert first.status_code == 200, first.text
    assert first.json()["total"] == 6 and first.json()["next_cursor"] == 4
    second = client.get(f"/api/workspaces/route-exp-target/runs/{run_id}/items?cursor=4&limit=4")
    assert len(second.json()["items"]) == 2 and second.json()["next_cursor"] is None
    assert (
        client.get(f"/api/workspaces/route-exp-target/runs/{run_id}/items?limit=0").status_code
        == 422
    )

    issued = client.post(
        "/api/workspaces/route-exp-target/api-tokens", json={"label": "expansion-reader"}
    )
    assert issued.status_code == 201, issued.text
    api_client = client.__class__(client.app)
    api_client.headers["authorization"] = f"Bearer {issued.json()['api_token']}"
    assert (
        api_client.get(f"/api/workspaces/route-exp-target/runs/{run_id}/items").status_code == 200
    )
    assert api_client.get("/api/workspaces/route-exp-target/runs/unknown/items").status_code == 404
    assert (
        api_client.get("/api/workspaces/route-exp-target/jobs/unknown/input-sources").status_code
        == 404
    )
    foreign_issued = client.post(
        "/api/workspaces/route-exp-source/api-tokens", json={"label": "foreign-reader"}
    )
    assert foreign_issued.status_code == 201, foreign_issued.text
    foreign_client = client.__class__(client.app)
    foreign_client.headers["authorization"] = f"Bearer {foreign_issued.json()['api_token']}"
    assert (
        foreign_client.get(f"/api/workspaces/route-exp-target/runs/{run_id}/items").status_code
        == 404
    )
    assert (
        foreign_client.post(f"/api/workspaces/route-exp-target/runs/{run_id}/resume").status_code
        == 404
    )
    assert job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation"

    resumed = client.post(f"/api/workspaces/route-exp-target/runs/{run_id}/resume")
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["batch"]["status"] == "pending"
    assert client.post(f"/api/workspaces/route-exp-target/runs/{run_id}/resume").status_code == 409
    drain_feeder(feeder)
    listed = client.get("/api/workspaces/route-exp-target/runs")
    assert [run["id"] for run in listed.json()["runs"]] == [run_id]

    with job_db.read() as conn:
        job = conn.execute(
            "select id from jobs where run_id=%s order by id limit 1", (run_id,)
        ).fetchone()
    lineage = client.get(f"/api/workspaces/route-exp-target/jobs/{job['id']}/input-sources")
    assert lineage.status_code == 200, lineage.text
    assert lineage.json()["run_id"] == run_id
    assert len(lineage.json()["sources"]) == 1
    assert "storage_key" not in lineage.text
    assert lineage.json()["params"]["variant"] in {"v-0", "v-1", "v-2"}
    assert (
        api_client.get(
            f"/api/workspaces/route-exp-target/jobs/{job['id']}/input-sources"
        ).status_code
        == 200
    )
    assert (
        client.get(f"/api/workspaces/route-exp-source/jobs/{job['id']}/input-sources").status_code
        == 404
    )


def test_expansion_read_endpoints_require_auth(anon_client) -> None:
    assert anon_client.get("/api/workspaces/ws/runs/run/items").status_code == 401
    assert anon_client.get("/api/workspaces/ws/jobs/job/input-sources").status_code == 401
