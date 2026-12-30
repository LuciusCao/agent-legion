from __future__ import annotations

from fastapi.testclient import TestClient

from server.app.workflows.definition import workflow_definition_from_mapping
from server.app.workflows.revision_format import serialize_definition

WORKSPACE = "memo-preview-r1"


def _definition(shared_output: bool = False):
    return workflow_definition_from_mapping(
        {
            "key": WORKSPACE,
            "label": "Memo preview",
            "nodes": {
                "_start": {"type": "start"},
                "extract": {"type": "code", "memoize": True, "outputs": ["extract.json"]},
                "generate": {
                    "type": "code",
                    "inputs": ["extract.json"],
                    "outputs": ["result.json" if shared_output else "generate.json"],
                },
                "shared": {
                    "type": "code",
                    "memoize": True,
                    "outputs": ["result.json" if shared_output else "shared.json"],
                },
                "independent": {
                    "type": "code",
                    "memoize": True,
                    "outputs": ["independent.json"],
                },
            },
            "edges": [
                {"from": "_start", "to": "extract"},
                {"from": "extract", "to": "generate"},
                {"from": "_start", "to": "shared"},
                {"from": "_start", "to": "independent"},
            ],
        }
    )


def _workspace(client: TestClient, shared_output: bool = False) -> None:
    response = client.post("/api/workspaces", json={"id": WORKSPACE, "name": "Memo preview"})
    assert response.status_code == 200, response.text
    client.app.state.memo_preview_definition = _definition(shared_output)


def _job(
    client: TestClient, job_id: str, failed_node: str | None = None, category: str = "technical"
) -> str:
    definition = client.app.state.memo_preview_definition
    with client.app.state.job_db.write() as conn:
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id, status,"
            " workflow_definition_snapshot_json) values (%s, %s, 'test', %s, %s, %s)",
            (
                job_id,
                WORKSPACE,
                job_id,
                "failed" if failed_node else "completed",
                serialize_definition(definition),
            ),
        )
        for node_key in ("extract", "generate", "shared", "independent"):
            conn.execute(
                "insert into job_nodes(job_id, node_key, status) values (%s, %s, %s)",
                (job_id, node_key, "failed" if node_key == failed_node else "completed"),
            )
        if failed_node:
            conn.execute(
                "insert into node_runs(job_id, node_key, status, error_message,"
                " failure_category, failure_detail, finished_at)"
                " values (%s, %s, 'failed', 'boom', %s, 'timeout', current_timestamp)",
                (job_id, failed_node, category),
            )
    return job_id


def _preview(client: TestClient, payload: dict):
    response = client.post(f"/api/workspaces/{WORKSPACE}/jobs/batch-rerun/preview", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_upstream_only_and_independent_branch_use_actual_reset_closure(client) -> None:
    _workspace(client)
    _job(client, "upstream-only")
    before = client.app.state.job_db.list_job_nodes("upstream-only")

    generate = _preview(client, {"job_ids": ["upstream-only"], "node_key": "generate"})
    extract = _preview(client, {"job_ids": ["upstream-only"], "node_key": "extract"})
    independent = _preview(client, {"job_ids": ["upstream-only"], "node_key": "independent"})

    assert generate["plans"][0].get("memoize_eligible_node_keys") is None
    assert extract["plans"][0]["memoize_eligible_node_keys"] == ["extract"]
    assert independent["plans"][0]["memoize_eligible_node_keys"] == ["independent"]
    assert generate["plans"][0]["planned_targets"] == ["generate"]
    assert client.app.state.job_db.list_job_nodes("upstream-only") == before


def test_shared_output_producer_is_included_from_the_real_closure(client) -> None:
    _workspace(client, shared_output=True)
    _job(client, "shared-output")

    preview = _preview(client, {"job_ids": ["shared-output"], "node_key": "generate"})

    assert preview["plans"][0]["planned_targets"] == ["generate"]
    assert preview["plans"][0]["memoize_eligible_node_keys"] == ["shared"]


def test_failure_category_and_exclusions_project_only_actual_targets(client) -> None:
    _workspace(client)
    _job(client, "technical-generate", failed_node="generate", category="technical")
    _job(client, "business-generate", failed_node="generate", category="business")
    _job(client, "excluded-independent", failed_node="independent", category="technical")

    technical = _preview(
        client,
        {
            "filter": {"status": "failed", "search": "technical-generate"},
            "exclude_ids": ["excluded-independent"],
            "failure_category": "technical",
            "from_node_key": "generate",
        },
    )
    business = _preview(
        client,
        {"job_ids": ["business-generate"], "failure_category": "business"},
    )
    from_extract = _preview(
        client,
        {
            "job_ids": ["technical-generate"],
            "failure_category": "technical",
            "from_node_key": "extract",
        },
    )

    assert [
        (plan["job_id"], plan.get("memoize_eligible_node_keys")) for plan in technical["plans"]
    ] == [("technical-generate", None)]
    assert business["plans"][0]["memoize_eligible_node_keys"] == ["extract"]
    assert from_extract["plans"][0]["memoize_eligible_node_keys"] == ["extract"]
