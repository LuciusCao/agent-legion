from __future__ import annotations

import json

from fastapi.testclient import TestClient

from scripts.export_openapi import build_openapi_schema
from server.app.services.node_memo_events import persist_node_memo_event
from server.app.workflows.definition import workflow_definition_from_mapping
from server.app.workflows.revision_format import serialize_definition

WORKSPACE = "memo-read-api"
JOB_ID = "memo-read-job"
SOURCE_JOB = "deleted-source-job"
FINGERPRINT = "ab" * 32


def _definition():
    return workflow_definition_from_mapping(
        {
            "key": WORKSPACE,
            "label": "Memo read",
            "nodes": {
                "_start": {"type": "start"},
                "a": {"type": "code", "memoize": True, "outputs": ["a.json"]},
            },
            "edges": [{"from": "_start", "to": "a"}],
        }
    )


def _reuse() -> dict:
    return {
        "event": "memo_cache_hit",
        "entry_id": "entry-1",
        "source_job_id": SOURCE_JOB,
        "source_node_run_id": 987654,
        "source_execution_generation": 4,
        "fingerprint_version": 1,
        "fingerprint_hash": FINGERPRINT,
        "node_execution_started": False,
        "worker_claim_count": 0,
        "sandbox_start_count": 0,
        "business_external_http_count": 0,
        "arbitrary_secret": "must-not-leak",
    }


def _seed(client: TestClient, snapshot: dict) -> None:
    response = client.post("/api/workspaces", json={"id": WORKSPACE, "name": "Memo read"})
    assert response.status_code == 200, response.text
    with client.app.state.job_db.write() as conn:
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id, status,"
            " workflow_definition_snapshot_json) values (%s, %s, 'test', %s, 'completed', %s)",
            (JOB_ID, WORKSPACE, JOB_ID, serialize_definition(_definition())),
        )
        conn.execute(
            "insert into job_nodes(job_id, node_key, status) values (%s, 'a', 'completed')",
            (JOB_ID,),
        )
        conn.execute(
            "insert into node_runs(job_id, node_key, status, runner, config_snapshot_json)"
            " values (%s, 'a', 'completed', 'memo_hit', %s)",
            (JOB_ID, json.dumps(snapshot)),
        )


def test_job_read_models_expose_only_public_hit_and_current_event_fields(client) -> None:
    _seed(client, {"_node_memo": {"reuse": _reuse(), "secret_config": "must-not-leak"}})
    assert persist_node_memo_event(
        client.app.state.job_db,
        {
            "event": "memo_cache_defer",
            "workspace_id": WORKSPACE,
            "node_key": "a",
            "reason": "storage_unavailable",
            "node_execution_started": False,
            "worker_claim_count": 0,
            "sandbox_start_count": 0,
            "business_external_http_count": 0,
            "cache_write_attempted": False,
        },
        job_id=JOB_ID,
        execution_generation=0,
    )

    detail_response = client.get(f"/api/jobs/{JOB_ID}")
    assert detail_response.status_code == 200, detail_response.text
    detail_text = detail_response.text
    assert "must-not-leak" not in detail_text
    assert "config_snapshot_json" not in detail_text
    detail = detail_response.json()
    assert detail["job"]["node_summaries"][0]["memoize"] is True
    assert detail["nodes"][0]["memoize"] is True
    assert detail["nodes"][0]["memo_event"] | {"first_seen_at": "x", "last_seen_at": "x"} == {
        "event": "memo_cache_defer",
        "reason": "storage_unavailable",
        "execution_generation": 0,
        "node_run_id": None,
        "fingerprint_version": None,
        "fingerprint_hash": None,
        "node_execution_started": False,
        "worker_claim_count": 0,
        "sandbox_start_count": 0,
        "business_external_http_count": 0,
        "cache_write_attempted": False,
        "occurrence_count": 1,
        "first_seen_at": "x",
        "last_seen_at": "x",
    }
    run = detail["runs"][0]
    assert run["runner"] == "memo_hit"
    assert run["memo_reuse"] == {
        "entry_id": "entry-1",
        "source_job_id": SOURCE_JOB,
        "source_node_run_id": 987654,
        "source_execution_generation": 4,
        "fingerprint_version": 1,
        "fingerprint_hash": FINGERPRINT,
        "node_execution_started": False,
        "worker_claim_count": 0,
        "sandbox_start_count": 0,
        "business_external_http_count": 0,
    }

    workspace_runs = client.get(f"/api/workspaces/{WORKSPACE}/node-runs")
    assert workspace_runs.status_code == 200, workspace_runs.text
    assert workspace_runs.json()["runs"][0]["memo_reuse"]["source_job_id"] == SOURCE_JOB


def test_malformed_reuse_is_hidden_without_exposing_arbitrary_audit(client) -> None:
    reuse = {key: value for key, value in _reuse().items() if key != "worker_claim_count"}
    _seed(client, {"_node_memo": {"reuse": reuse}, "plaintext": "must-not-leak"})

    response = client.get(f"/api/jobs/{JOB_ID}")

    assert response.status_code == 200, response.text
    assert "must-not-leak" not in response.text
    run = response.json()["runs"][0]
    assert run["runner"] == "memo_hit"
    assert run["memo_reuse"] is None


def test_generated_contract_has_bounded_memo_models_and_force_defaults(tmp_path) -> None:
    schema = build_openapi_schema(tmp_path)["components"]["schemas"]
    assert set(schema["NodeMemoReuseResponse"]["properties"]) == {
        "entry_id",
        "source_job_id",
        "source_node_run_id",
        "source_execution_generation",
        "fingerprint_version",
        "fingerprint_hash",
        "node_execution_started",
        "worker_claim_count",
        "sandbox_start_count",
        "business_external_http_count",
    }
    assert "config_snapshot_json" not in schema["NodeRunResponse"]["properties"]
    assert "memo_event" in schema["JobNodeResponse"]["properties"]
    for name in ("JobRerunRequest", "JobBatchRerunRequest", "JobRerunByFailureRequest"):
        assert "force_recompute" in schema[name]["properties"]
        assert "force_recompute" not in schema[name].get("required", [])
