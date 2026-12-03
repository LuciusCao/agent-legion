from __future__ import annotations

import pytest

from server.app.services.job_errors import NotFoundError
from server.app.services.job_patch_queries import JobPatchQueryService
from server.app.services.preview_panels import get_preview_context
from server.app.services.run_batch_feeder import RunBatchFeeder
from server.app.services.studio_agent_job_tools import StudioAgentJobToolsService
from tests.fakes.storage import FakeObjectStorage
from tests.routes.shared_resources.helpers import create_user
from tests.services.run_expansion.helpers import (
    complete_planning_with_items,
    create_plain_job,
    drain_feeder,
    manifest_item,
    publish_expansion_workflow,
    seed_failed_expansion_pair,
    seed_share,
    upload_planning_artifact,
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
    descriptors = [
        {"source_job_id": str(job["id"]), "params": {"variant": f"v-{index}"}}
        for job in jobs
        for index in range(3)
    ]
    descriptors[0]["title"] = "第 1 题 · 三角形 📐"
    complete_planning_with_items(job_db, settings, batch, descriptors)
    feeder = RunBatchFeeder(job_db, settings, materials_service=client.app.state.materials_service)
    assert feeder.consume_once() is True

    first = client.get(f"/api/workspaces/route-exp-target/runs/{run_id}/items?limit=4")
    assert first.status_code == 200, first.text
    assert first.json()["total"] == 6 and first.json()["next_cursor"] == 4
    assert first.json()["items"][0]["title"] == "第 1 题 · 三角形 📐"
    assert first.json()["items"][1]["title"] == (
        f"{first.json()['items'][1]['source_job_id'][-12:]} · item 2"
    )
    assert len(first.json()["planning_content_hash"]) == 64
    assert "planning_artifact" not in first.json()
    assert "target_spec" not in first.json()
    second = client.get(f"/api/workspaces/route-exp-target/runs/{run_id}/items?cursor=4&limit=4")
    assert len(second.json()["items"]) == 2 and second.json()["next_cursor"] is None
    assert second.json()["planning_content_hash"] == first.json()["planning_content_hash"]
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


def test_planning_run_detail_is_hidden_from_public_run_projection(client, monkeypatch) -> None:
    job_db = client.app.state.job_db
    settings = client.app.state.settings
    monkeypatch.setattr(settings.executor_runtime.workflows, "custom_nodes_enabled", True)
    storage = FakeObjectStorage()
    client.app.state.materials_service.storage = storage
    receipt, source_jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id="detail-source",
        target_workspace_id="detail-target",
    )
    publish_expansion_workflow(job_db, "detail-target")
    accepted = client.post(
        "/api/workspaces/detail-target/runs",
        json={"items": [manifest_item(receipt, source_jobs)]},
    )
    assert accepted.status_code == 202, accepted.text
    parent_run_id = accepted.json()["run"]["id"]
    batch = job_db.get_run_batch(parent_run_id)
    planning_run_id = str(batch["planning_run_id"])
    planning_job_id = str(batch["planning_job_id"])

    listed = client.get("/api/workspaces/detail-target/runs")
    assert listed.status_code == 200, listed.text
    assert [run["id"] for run in listed.json()["runs"]] == [parent_run_id]
    raw_planning = job_db.get_run(planning_run_id)
    assert raw_planning is not None
    assert raw_planning["source_kind"] == "run_expansion_planning"

    parent = client.get(f"/api/workspaces/detail-target/runs/{parent_run_id}")
    assert parent.status_code == 200, parent.text
    assert parent.json()["run"]["id"] == parent_run_id
    planning = client.get(f"/api/workspaces/detail-target/runs/{planning_run_id}")
    assert planning.status_code == 404, planning.text
    assert client.get(f"/api/jobs/{planning_job_id}").status_code == 404

    unknown = client.get("/api/workspaces/detail-target/runs/unknown")
    assert unknown.status_code == 404
    wrong_workspace = client.get(f"/api/workspaces/detail-source/runs/{parent_run_id}")
    assert wrong_workspace.status_code == 404
    outsider, _ = create_user(client, "detail-outsider", {"detail-source": "editor"})
    foreign = outsider.get(f"/api/workspaces/detail-target/runs/{planning_run_id}")
    assert foreign.status_code == 404
    assert job_db.get_run(planning_run_id) is not None


def test_expansion_read_endpoints_require_auth(anon_client) -> None:
    assert anon_client.get("/api/workspaces/ws/runs/run").status_code == 401
    assert anon_client.get("/api/workspaces/ws/runs/run/items").status_code == 401
    assert anon_client.get("/api/workspaces/ws/jobs/job/input-sources").status_code == 401
    assert anon_client.get("/api/workspaces/ws/run-expansion").status_code == 401


def test_run_expansion_runtime_projection_is_member_readable_and_secret_safe(client) -> None:
    job_db = client.app.state.job_db
    for workspace_id in ("runtime-target", "runtime-other", "runtime-empty"):
        response = client.post("/api/workspaces", json={"id": workspace_id, "name": workspace_id})
        assert response.status_code == 200, response.text
    publish_expansion_workflow(
        job_db,
        "runtime-target",
        planning_config_schema={
            "type": "object",
            "properties": {
                "variant": {
                    "type": "string",
                    "description": "Public variant",
                    "default": "v-a",
                    "enum": ["v-a", "v-b"],
                },
                "credential": {"type": "string", "secret": True},
                "vault_reference": {"type": "string", "secret_ref": True},
            },
            "required": ["variant", "credential", "vault_reference"],
        },
    )
    editor, _ = create_user(client, "runtime-editor", {"runtime-target": "editor"})
    viewer, _ = create_user(client, "runtime-viewer", {"runtime-target": "viewer"})
    outsider, _ = create_user(client, "runtime-outsider", {"runtime-other": "editor"})

    for member in (client, editor, viewer):
        response = member.get("/api/workspaces/runtime-target/run-expansion")
        assert response.status_code == 200, response.text
        payload = response.json()
        assert set(payload) == {"run_expansion", "node"}
        assert payload["run_expansion"] == {"node": "prepare", "artifact": "run_items.json"}
        assert set(payload["node"]) == {"key", "label", "config_schema"}
        assert payload["node"]["key"] == "prepare"
        assert payload["node"]["label"] == "prepare"
        assert payload["node"]["config_schema"] == {
            "type": "object",
            "properties": {
                "variant": {
                    "type": "string",
                    "description": "Public variant",
                    "default": "v-a",
                    "enum": ["v-a", "v-b"],
                }
            },
            "required": ["variant"],
        }
        assert "credential" not in response.text
        assert "vault_reference" not in response.text
        assert "definition_yaml" not in payload
        assert "execution" not in payload["node"]
        assert "config" not in payload["node"]

    assert outsider.get("/api/workspaces/runtime-target/run-expansion").status_code == 404
    assert editor.get("/api/workspaces/runtime-target/workflow-revisions/active").status_code == 403
    missing = client.get("/api/workspaces/runtime-empty/run-expansion")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "No active workflow revision"


def test_run_expansion_runtime_projection_returns_null_without_declaration(client) -> None:
    response = client.post("/api/workspaces", json={"id": "runtime-plain", "name": "runtime-plain"})
    assert response.status_code == 200, response.text
    publish_expansion_workflow(client.app.state.job_db, "runtime-plain", with_expansion=False)

    response = client.get("/api/workspaces/runtime-plain/run-expansion")
    assert response.status_code == 200, response.text
    assert response.json() == {"run_expansion": None, "node": None}


def test_planning_job_is_hidden_from_unfiltered_job_surfaces_and_operations(
    client, monkeypatch
) -> None:
    job_db = client.app.state.job_db
    settings = client.app.state.settings
    monkeypatch.setattr(settings.executor_runtime.workflows, "custom_nodes_enabled", True)
    storage = FakeObjectStorage()
    client.app.state.materials_service.storage = storage
    receipt, source_jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id="visibility-source",
        target_workspace_id="visibility-target",
    )
    publish_expansion_workflow(job_db, "visibility-target")
    accepted = client.post(
        "/api/workspaces/visibility-target/runs",
        json={"items": [manifest_item(receipt, source_jobs)]},
    )
    assert accepted.status_code == 202, accepted.text
    batch = job_db.get_run_batch(accepted.json()["run"]["id"])
    planning_id = str(batch["planning_job_id"])
    ordinary = create_plain_job(job_db, "visibility-target", "ordinary-visible")
    ordinary_id = str(ordinary["id"])

    legacy = client.get("/api/workspaces/visibility-target/jobs?limit=100")
    assert legacy.status_code == 200, legacy.text
    assert {job["id"] for job in legacy.json()["jobs"]} == {ordinary_id}
    snapshot = client.get("/api/workspaces/visibility-target/jobs/snapshot?limit=100")
    assert snapshot.status_code == 200, snapshot.text
    assert {job["id"] for job in snapshot.json()["jobs"]} == {ordinary_id}
    assert snapshot.json()["total"] == 1
    assert snapshot.json()["stats"] == {"pending": 1}
    facets = client.get("/api/workspaces/visibility-target/jobs/facets")
    assert facets.status_code == 200, facets.text
    assert facets.json()["total"] == 1
    assert facets.json()["status_counts"] == {"pending": 1}
    stats = client.get("/api/workspaces/visibility-target/stats")
    assert stats.status_code == 200, stats.text
    assert stats.json()["job_stats"] == {"pending": 1}

    patch_queries = JobPatchQueryService(job_db, settings)
    patched = patch_queries.list_patch_summaries("visibility-target", [planning_id, ordinary_id])
    assert {job["id"] for job in patched} == {ordinary_id}
    studio = StudioAgentJobToolsService(job_db, settings)
    assert {job["id"] for job in studio.list_jobs("visibility-target")["jobs"]} == {ordinary_id}
    with pytest.raises(NotFoundError, match="Job not found"):
        studio.get_job_detail("visibility-target", planning_id)
    with pytest.raises(NotFoundError, match="Job not found"):
        get_preview_context(job_db, settings, "visibility-target", planning_id)

    for path in (
        f"/api/jobs/{planning_id}",
        f"/api/workspaces/visibility-target/jobs/{planning_id}",
        f"/api/jobs/{planning_id}/artifacts/run_items.json",
        f"/api/workspaces/visibility-target/jobs/{planning_id}/input-sources",
    ):
        response = client.get(path)
        assert response.status_code == 404, (path, response.text)
    assert client.get(f"/api/jobs/{ordinary_id}").status_code == 200
    for path, payload in (
        (f"/api/jobs/{planning_id}/run-to", {"target_node_key": "missing"}),
        (f"/api/jobs/{planning_id}/nodes/missing/rerun", None),
        (f"/api/jobs/{planning_id}/continue", {}),
        (f"/api/jobs/{planning_id}/upgrade-workflow", {}),
    ):
        response = client.post(path, json=payload)
        assert response.status_code == 404, (path, response.text)

    deleted = client.delete(f"/api/jobs/{planning_id}")
    assert deleted.status_code == 404, deleted.text
    assert job_db.get_job(planning_id) is not None

    batch_pause = client.post(
        "/api/workspaces/visibility-target/jobs/batch-pause",
        json={"job_ids": [planning_id]},
    )
    assert batch_pause.status_code == 200, batch_pause.text
    assert batch_pause.json()["results"] == []
    assert not job_db.get_job(planning_id)["execution_paused"]

    assert job_db.get_job(planning_id) is not None
    assert job_db.list_jobs_by_ids("visibility-target", [planning_id]) == []
    internal = job_db.list_jobs_by_ids("visibility-target", [planning_id], include_internal=True)
    assert [job["id"] for job in internal] == [planning_id]


@pytest.mark.parametrize("object_backed", [False, True])
def test_api_token_cannot_read_internal_planning_job(client, monkeypatch, object_backed) -> None:
    job_db = client.app.state.job_db
    settings = client.app.state.settings
    monkeypatch.setattr(settings.executor_runtime.workflows, "custom_nodes_enabled", True)
    storage = FakeObjectStorage()
    client.app.state.materials_service.storage = storage
    receipt, source_jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id="token-visibility-source",
        target_workspace_id="token-visibility-target",
    )
    publish_expansion_workflow(job_db, "token-visibility-target")
    accepted = client.post(
        "/api/workspaces/token-visibility-target/runs",
        json={"items": [manifest_item(receipt, source_jobs)]},
    )
    assert accepted.status_code == 202, accepted.text
    batch = job_db.get_run_batch(accepted.json()["run"]["id"])
    planning_id = str(batch["planning_job_id"])
    complete_planning_with_items(
        job_db,
        settings,
        batch,
        [{"source_job_id": str(source_jobs[0]["id"]), "params": {"variant": "internal"}}],
    )
    if object_backed:
        client.app.state.job_artifact_objects.storage = storage
        upload_planning_artifact(job_db, storage, job_db.get_job(planning_id), b'{"object": true}')
    ordinary = create_plain_job(job_db, "token-visibility-target", "token-visible-ordinary")

    issued = client.post(
        "/api/workspaces/token-visibility-target/api-tokens", json={"label": "planning-reader"}
    )
    assert issued.status_code == 201, issued.text
    api_client = client.__class__(client.app)
    api_client.headers["authorization"] = f"Bearer {issued.json()['api_token']}"
    paths = [
        f"/api/workspaces/token-visibility-target/jobs/{planning_id}/input-sources",
        f"/api/workspaces/token-visibility-target/jobs/{planning_id}",
        f"/api/workspaces/token-visibility-target/jobs/{planning_id}/artifacts",
        f"/api/workspaces/token-visibility-target/jobs/{planning_id}/artifacts/run_items.json/raw",
    ]
    responses = {path: api_client.get(path) for path in paths}
    assert {path: response.status_code for path, response in responses.items()} == dict.fromkeys(
        paths, 404
    ), {path: response.text for path, response in responses.items()}
    for path in paths:
        unknown = api_client.get(path.replace(planning_id, "unknown-planning"))
        assert unknown.status_code == 404, (path, unknown.text)

    foreign_issued = client.post(
        "/api/workspaces/token-visibility-source/api-tokens", json={"label": "foreign-reader"}
    )
    assert foreign_issued.status_code == 201, foreign_issued.text
    foreign_client = client.__class__(client.app)
    foreign_client.headers["authorization"] = f"Bearer {foreign_issued.json()['api_token']}"
    for path in paths:
        foreign = foreign_client.get(path)
        assert foreign.status_code == 404, (path, foreign.text)

    ordinary_status = api_client.get(
        f"/api/workspaces/token-visibility-target/jobs/{ordinary['id']}"
    )
    assert ordinary_status.status_code == 200, ordinary_status.text
    assert job_db.get_job(planning_id) is not None


@pytest.mark.parametrize("selection_kind", ["planning_ids", "planning_filter", "mixed_ids"])
def test_rerun_by_failure_explicit_empty_selection_is_noop(client, selection_kind) -> None:
    job_db = client.app.state.job_db
    pair = seed_failed_expansion_pair(
        job_db,
        client.app.state.settings,
        FakeObjectStorage(),
        source_workspace_id="r4-http-source",
        target_workspace_id="r4-http-target",
    )
    planning = pair["planning"]
    ordinary = pair["ordinary"]
    payload = {
        "category": "technical",
        "strategy": "rerun_self",
        "job_ids": {
            "planning_ids": [planning["id"]],
            "planning_filter": [],
            "mixed_ids": [planning["id"], ordinary["id"]],
        }[selection_kind],
    }
    if selection_kind == "planning_filter":
        payload["filter"] = {"search": planning["id"]}

    response = client.post("/api/workspaces/r4-http-target/jobs/rerun-by-failure", json=payload)
    assert response.status_code == 200, response.text
    if selection_kind == "mixed_ids":
        results = response.json()["results"]
        assert [row["job_id"] for row in results] == [ordinary["id"]]
        assert results[0]["status"] == "succeeded"
        assert job_db.get_job(ordinary["id"])["status"] == "queued"
        assert job_db.get_job(ordinary["id"])["execution_generation"] == 1
    else:
        assert response.json()["results"] == []
        assert job_db.get_job(ordinary["id"])["status"] == "failed"
        assert job_db.get_job(ordinary["id"])["execution_generation"] == 0
    assert job_db.get_job(planning["id"])["status"] == "failed"
    assert job_db.get_job(planning["id"])["execution_generation"] == 0


def test_failed_planning_is_hidden_from_failure_views_studio_and_dag(client) -> None:
    job_db = client.app.state.job_db
    pair = seed_failed_expansion_pair(
        job_db,
        client.app.state.settings,
        FakeObjectStorage(),
        source_workspace_id="r4-views-source",
        target_workspace_id="r4-views-target",
    )
    planning = pair["planning"]
    ordinary = pair["ordinary"]

    failures = client.get("/api/workspaces/r4-views-target/failed-node-runs?category=technical")
    assert failures.status_code == 200, failures.text
    assert [row["job_id"] for row in failures.json()["runs"]] == [ordinary["id"]]
    assert "review planning failure marker" not in failures.text

    studio = StudioAgentJobToolsService(job_db, client.app.state.settings)
    assert studio._recent_failures("r4-views-target", "prepare", exclude_job="") == []
    visible = studio._recent_failures("r4-views-target", "consume", exclude_job="")
    assert [row["job_id"] for row in visible] == [ordinary["id"]]
    assert visible[0]["error_message"] == "ordinary visible failure"

    dag = client.get("/api/workspaces/r4-views-target/dag")
    assert dag.status_code == 200, dag.text
    nodes = {node["key"]: node for node in dag.json()["nodes"]}
    assert nodes["prepare"]["status_counts"]["failed"] == 0
    assert nodes["consume"]["status_counts"]["failed"] == 1

    direct = client.get(f"/api/jobs/{planning['id']}/runs/{pair['planning_node_run']['id']}/log")
    assert direct.status_code == 404
    raw = job_db.get_node_run(planning["id"], pair["planning_node_run"]["id"])
    assert raw["error_message"] == "review planning failure marker"
    internal = job_db.list_jobs_by_ids("r4-views-target", [planning["id"]], include_internal=True)
    assert [row["id"] for row in internal] == [planning["id"]]
