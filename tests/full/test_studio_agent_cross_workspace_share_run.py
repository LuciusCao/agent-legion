"""Real MCP package discovery -> Share -> two gates -> remote Worker (#1661)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from server.app.agent_broker.code_dispatch import CodeDispatchService
from server.app.auth import scoped_tokens
from server.app.auth.sessions import hash_token
from tests.fakes.storage import FakeObjectStorage
from tests.full import test_package_share_worker_e2e as worker_e2e
from tests.helpers import wait_for_predicate
from tests.helpers.agent_worker_api import authenticate_admin, issue_scoped_token
from tests.mcp_server import test_http_app as mcp_http
from tests.routes.shared_resources.helpers import create_user
from tests.services.package_shares.helpers import ready_package
from worker import bundle_fetch, material_fetch
from worker.claim_budget import pass_budget

pytestmark = pytest.mark.full_gate

SOURCE = "run-handoff-source-a"
TARGET = worker_e2e.TARGET_WS
SOURCE_WORKER = "run-handoff-source-only-worker"


def _confirm(session, request: dict, key: str):
    return session.post(
        f"/api/studio-agent/action-requests/{request['id']}/confirm",
        json={
            "expected_payload_hash": request["payload_hash"],
            "expected_version": request["version"],
            "confirmation_key": key,
        },
    )


def _target_counts(job_db) -> dict[str, int]:
    with job_db.read() as conn:
        return {
            table: int(
                conn.execute(
                    f"select count(*) as n from {table} where workspace_id=%s", (TARGET,)
                ).fetchone()["n"]
            )
            for table in ("materials", "material_bundles", "runs", "jobs")
        }


def _assert_target_objects(job_db, storage: FakeObjectStorage) -> None:
    with job_db.read() as conn:
        keys = [
            str(row["storage_key"])
            for row in conn.execute(
                "select storage_key from materials where workspace_id=%s", (TARGET,)
            ).fetchall()
        ]
    assert keys
    missing = [key for key in keys if key not in storage.objects]
    assert not missing, {"missing": missing, "deleted": storage.deleted}


def _register_source_worker(client):
    worker = worker_e2e._WorkerHttpClient(client)
    credential = issue_scoped_token(client, SOURCE)
    registered = worker.register(
        {
            "worker_id": SOURCE_WORKER,
            "name": SOURCE_WORKER,
            "runtimes": [],
            "models": [],
            "max_concurrency": 1,
            "max_code_concurrency": 2,
        },
        [credential],
    )
    assert registered["allowed_workspaces"] == [SOURCE]
    assert worker.token
    return worker


def test_mcp_discovers_shareable_package_and_hands_share_receipt_to_worker_run(
    app_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = app_factory()
    app.state.workspace_worker_control.resume(TARGET)
    monkeypatch.setattr(app.state.settings.executor_runtime.workflows, "custom_nodes_enabled", True)
    storage = FakeObjectStorage()
    app.state.job_artifact_objects.storage = storage
    app.state.materials_service.storage = storage
    job_db = app.state.job_db
    settings = app.state.settings
    from fastapi.testclient import TestClient

    client = TestClient(app)
    client.__enter__()
    try:
        authenticate_admin(client)
        for workspace_id in (SOURCE, TARGET):
            response = client.post(
                "/api/workspaces", json={"id": workspace_id, "name": workspace_id}
            )
            assert response.status_code == 200, response.text
        older, _older_jobs, _ = ready_package(
            job_db,
            settings,
            storage,
            [b"run-handoff-older-package"],
            source_workspace_id=SOURCE,
            target_workspace_id=TARGET,
        )
        latest, source_jobs, _ = ready_package(
            job_db,
            settings,
            storage,
            [worker_e2e.SOURCE_PAYLOAD],
            source_workspace_id=SOURCE,
            target_workspace_id=TARGET,
        )
        with job_db.write() as conn:
            building_id = int(
                conn.execute(
                    "insert into workspace_packages("
                    "workspace_id, path, name, job_count, size_bytes, locked, kind, status)"
                    " values (%s, '/private/building', 'newest-but-building', 0, 0, 0,"
                    " 'immutable', 'building') returning id",
                    (SOURCE,),
                ).fetchone()["id"]
            )
        worker_e2e._publish_workflow(job_db)
        session, user_id = create_user(
            client, "run-handoff-full-editor", {SOURCE: "viewer", TARGET: "editor"}
        )
        token = scoped_tokens.mint_scoped_token(job_db, user_id, origin="run", workspace_id=TARGET)
        chat_session = job_db.create_studio_chat_session(TARGET, user_id, "agent-x")
        mcp_http._use_test_loopback(client, monkeypatch)
        mcp_session = mcp_http._open_session(client, token, session_id=chat_session)
        request_id = 100

        def call(name: str, arguments: dict) -> dict:
            nonlocal request_id
            request_id += 1
            response = mcp_http._post(
                client,
                token,
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
                session_id=chat_session,
                mcp_session=mcp_session,
            )
            assert response.status_code == 200, response.text
            assert token not in response.text
            assert hash_token(token) not in response.text
            result = mcp_http._sse_data(response)["result"]
            assert not result.get("isError"), result
            text = result["content"][0]["text"]
            assert not text.startswith("HTTP "), text
            return json.loads(text)

        listed_tools = mcp_http._post(
            client,
            token,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            session_id=chat_session,
            mcp_session=mcp_session,
        )
        assert listed_tools.status_code == 200, listed_tools.text
        tool_names = {tool["name"] for tool in mcp_http._sse_data(listed_tools)["result"]["tools"]}
        assert "list_target_release_packages" in tool_names
        discovered = call(
            "list_target_release_packages", {"target_workspace_id": SOURCE, "limit": 10}
        )
        assert [package["id"] for package in discovered["packages"]] == [
            building_id,
            int(latest["package_id"]),
            int(older["package_id"]),
        ]
        source_package = next(package for package in discovered["packages"] if package["shareable"])
        assert source_package["id"] == int(latest["package_id"])
        for forbidden in ('"path"', "storage_key", "signed_url", "download_url", token):
            assert forbidden not in json.dumps(discovered)
        frozen_jobs = call(
            "list_target_release_package_jobs",
            {"target_workspace_id": SOURCE, "package_id": source_package["id"], "limit": 10},
        )["jobs"]
        assert [job["job_id"] for job in frozen_jobs] == [str(source_jobs[0]["id"])]

        share_arguments = {
            "target_workspace_id": TARGET,
            "source_workspace_id": SOURCE,
            "source_package_id": source_package["id"],
            "expected_package_manifest_hash": source_package["package_manifest_hash"],
            "idempotency_key": "run-handoff-full-share-v1",
        }
        before_objects = dict(storage.objects)
        before_counts = _target_counts(job_db)
        share_pending = call("request_package_share", share_arguments)["request"]
        assert share_pending["status"] == "pending"
        assert storage.objects == before_objects
        assert _target_counts(job_db) == before_counts == dict.fromkeys(before_counts, 0)
        share_confirmed = _confirm(session, share_pending, "run-handoff-full-share-confirm")
        assert share_confirmed.status_code == 200, share_confirmed.text
        assert share_confirmed.json()["request"]["result"]["share_status"] == "ready"
        _assert_target_objects(job_db, storage)

        agent_receipt = call(
            "get_target_action_request",
            {"target_workspace_id": TARGET, "request_id": share_pending["id"]},
        )["request"]
        material_id = agent_receipt["result"]["manifest_material_id"]
        assert material_id == share_confirmed.json()["request"]["result"]["manifest_material_id"]
        share_replay = call("request_package_share", share_arguments)["request"]
        assert share_replay["result"]["manifest_material_id"] == material_id
        assert _target_counts(job_db)["material_bundles"] == 1
        _assert_target_objects(job_db, storage)

        run_arguments = {
            "target_workspace_id": TARGET,
            "items": [
                {
                    "type": "material",
                    "material_id": material_id,
                    "params": {
                        "source_job_ids": [str(job["job_id"]) for job in frozen_jobs],
                        "variants": ["en-US"],
                    },
                }
            ],
            "idempotency_key": "run-handoff-full-run-v1",
        }
        run_pending = call("request_run_create", run_arguments)["request"]
        assert run_pending["status"] == "pending"
        assert _target_counts(job_db)["runs"] == 0
        assert _target_counts(job_db)["jobs"] == 0
        first_gate = _confirm(session, run_pending, "run-handoff-full-run-confirm")
        assert first_gate.status_code == 200, first_gate.text
        first_result = first_gate.json()["request"]["result"]
        # accept synchronously assigns the planning job; the feeder may then legally
        # claim the batch for one tick before the receipt is read.
        assert first_result["batch_status"] in {"planning", "running"}
        run_id = first_result["run_id"]
        batch = job_db.get_run_batch(run_id)
        planning_job = job_db.get_job(str(batch["planning_job_id"]))
        assert planning_job["status"] == "queued"
        disabled_budget, _declared = pass_budget(
            set(),
            {},
            effective=1,
            targets=(1, 2),
            claim_enabled=False,
            pool_deferred=set(),
            upload_depth=0,
            backlog=None,
        )
        assert disabled_budget == {"agent": 0, "code": 0}
        assert share_confirmed.json()["request"]["status"] == "confirmed"
        assert first_gate.json()["request"]["status"] == "confirmed"
        _assert_target_objects(job_db, storage)

        worker_e2e._fake_velites(tmp_path, monkeypatch)
        worker_e2e._install_object_channel(monkeypatch, storage)
        assert bundle_fetch._open_download is material_fetch._open_download
        dispatch = CodeDispatchService(
            settings,
            app.state.agent_broker,
            app.state.artifact_store,
            job_db,
        )
        source_worker = _register_source_worker(client)
        target_worker = worker_e2e._register_worker(client)
        worker_e2e._enqueue_node(app, dispatch, planning_job, "prepare", worker_e2e.PLANNING_CODE)
        assert source_worker.claim_batch(SOURCE_WORKER, limit=1, agent_limit=0, code_limit=1) == []
        planning_claim, planning_outputs = worker_e2e._run_claimed_node(
            app,
            target_worker,
            tmp_path / "worker-root",
            planning_job,
            "prepare",
        )
        assert (
            planning_claim["manifest"]["runtime_context"]["material"]["material_id"] == material_id
        )
        planning_bytes = planning_outputs["run_items.json"]
        assert json.loads(planning_bytes)["items"] == [
            {
                "source_job_id": str(source_jobs[0]["id"]),
                "params": {"variant": "en-US", "ordinal": 0},
            }
        ]
        planning_job = job_db.get_job(str(planning_job["id"]))
        assert planning_job["status"] == "paused"
        assert planning_job["pause_reason"] == "target_reached"
        wait_for_predicate(
            lambda: job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation",
            timeout=15,
            interval=0.05,
        )
        preview = call(
            "preview_target_run_expansion",
            {"target_workspace_id": TARGET, "run_id": run_id, "cursor": 0, "limit": 100},
        )
        assert preview["planning_content_hash"] == hashlib.sha256(planning_bytes).hexdigest()
        assert preview["total"] == 1
        assert len(preview["items"]) == 1
        assert preview["items"][0]["source_job_id"] == str(source_jobs[0]["id"])
        assert preview["items"][0]["params"] == {"variant": "en-US", "ordinal": 0}

        resume_pending = call(
            "request_run_expansion_resume",
            {
                "target_workspace_id": TARGET,
                "run_id": run_id,
                "planning_content_hash": preview["planning_content_hash"],
                "items_total": preview["total"],
                "idempotency_key": "run-handoff-full-resume-v1",
            },
        )["request"]
        assert resume_pending["status"] == "pending"
        assert job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation"
        second_gate = _confirm(session, resume_pending, "run-handoff-full-resume-confirm")
        assert second_gate.status_code == 200, second_gate.text
        assert second_gate.json()["request"]["result"]["batch_status"] == "pending"

        wait_for_predicate(
            lambda: job_db.get_run_batch(run_id)["status"] == "completed",
            timeout=30,
            interval=0.05,
        )
        with job_db.read() as conn:
            rows = conn.execute("select * from jobs where run_id=%s", (run_id,)).fetchall()
        assert len(rows) == 1
        target_job = dict(rows[0])
        _assert_target_objects(job_db, storage)
        worker_e2e._remote_node(
            app,
            dispatch,
            target_worker,
            tmp_path / "worker-root",
            target_job,
            "prepare",
            worker_e2e.PLANNING_CODE,
        )
        _consume_claim, outputs = worker_e2e._remote_node(
            app,
            dispatch,
            target_worker,
            tmp_path / "worker-root",
            target_job,
            "consume",
            worker_e2e.CONSUME_CODE,
        )
        assert job_db.get_job(str(target_job["id"]))["status"] == "completed"
        assert outputs["output.bin"] == worker_e2e.SOURCE_PAYLOAD
        proof = json.loads(outputs["proof.json"])
        assert proof["params"] == {"variant": "en-US", "ordinal": 0}
        lineage = call(
            "get_target_job_input_sources",
            {"target_workspace_id": TARGET, "job_id": str(target_job["id"])},
        )
        (source,) = lineage["sources"]
        assert source["source_workspace_id"] == SOURCE
        assert source["source_package_id"] == source_package["id"]
        assert source["source_job_id"] == str(source_jobs[0]["id"])
        assert source["target_content_hash"] == worker_e2e.SOURCE_HASH
    finally:
        client.__exit__(None, None, None)
