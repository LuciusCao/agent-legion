"""Package-share manifest to remote Worker execution and artifact handoff (#1548)."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import stat
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, BinaryIO

import pytest
from fastapi.testclient import TestClient

from server.app.agent_broker.code_dispatch import CodeDispatchService
from server.app.executors.contracts import CodeCapabilityConfig
from server.app.services.job_errors import ConflictError
from server.app.services.materials import MaterialsService
from server.app.services.node_codes import NodeCodeService
from server.app.services.package_shares import PackageSharesService
from server.app.services.run_batch_feeder import RunBatchFeeder
from server.app.services.run_expansion import RunExpansionService
from server.app.services.run_service import RunService
from server.app.services.workflow_revision_format import definition_from_job_snapshot
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.storage_paths import job_log_dir, resolve_job_dir
from server.app.workflows.definition import workflow_definition_from_dict
from shared import code_sandbox
from shared.material_cache import MaterializeError
from tests.fakes.storage import FakeObjectStorage, etag_of
from tests.helpers.agent_worker_api import issue_scoped_token
from tests.services.package_shares.helpers import ready_package
from tests.services.run_expansion.helpers import PLANNING_CODE, drain_feeder
from worker.code_runner import execute_code
from worker.host.client import Client
from worker.status import ExecutionStatusReporter
from worker.upload.queue import UploadQueue

pytestmark = pytest.mark.full_gate

SOURCE_WS = "package-worker-source"
TARGET_WS = "package-worker-target"
WORKER_ID = "package-share-remote-worker"
SOURCE_PAYLOAD = b"\x00immutable-package\xff\nremote-worker-bytes"
SOURCE_HASH = hashlib.sha256(SOURCE_PAYLOAD).hexdigest()

CONSUME_CODE = """\
import hashlib
import json
from pathlib import Path
from workspace_libs.node_sdk import NodeContext, entrypoint

@entrypoint
def run(ctx: NodeContext) -> None:
    candidate = ctx.batch_payload["task_candidates"][0]
    input_document = json.loads(str(ctx.job["input_json"]))
    payload = (Path(ctx.material["path"]) / "result.json").read_bytes()
    ctx.artifacts.path("output.bin").write_bytes(payload)
    ctx.artifacts.write_json(
        "proof.json",
        {
            "content_hash": hashlib.sha256(payload).hexdigest(),
            "target_bundle_id": input_document["bundle_id"],
            "params": candidate["params"],
        },
    )
"""


class _WorkerHttpClient(Client):
    def __init__(self, client: TestClient) -> None:
        super().__init__("http://testserver")
        self._client = client
        self.bundle_downloads: list[str] = []
        self.result_statuses: list[int] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        data: bytes | BinaryIO | None = None,
        headers: dict[str, str | bytes] | None = None,
        timeout: float | None = None,
        stream_to: Path | None = None,
    ) -> tuple[int, bytes]:
        del timeout
        token_header = {"X-Agent-Worker-Token": self.token} if self.token else {}
        payload = data.read() if hasattr(data, "read") else data
        response = self._client.request(
            method,
            path,
            content=payload,
            headers={**token_header, **(headers or {})},
        )
        if method == "GET" and path.endswith("/bundle"):
            self.bundle_downloads.append(path)
        if method == "POST" and path.endswith("/result"):
            self.result_statuses.append(response.status_code)
        if stream_to is not None and response.status_code < 400:
            temporary = stream_to.with_suffix(stream_to.suffix + ".part")
            temporary.write_bytes(response.content)
            temporary.replace(stream_to)
            return response.status_code, b""
        return response.status_code, response.content


def _fake_velites(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "velites"
    script.write_text(
        '#!/usr/bin/env bash\nwhile [ "$1" != "--" ]; do shift; done\nshift\nexec "$@"\n',
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(code_sandbox, "BUNDLED_SANDBOX_DIR", tmp_path / "no-bundled-bin")
    monkeypatch.setattr(
        shutil, "which", lambda binary: str(script) if binary == "velites" else None
    )


def _install_object_channel(monkeypatch: pytest.MonkeyPatch, storage: Any) -> None:
    download_prefix = "https://s3.test/download/"
    upload_prefix = "https://s3.test/upload/"

    def open_download(url: str, *, if_match: str = "") -> io.BytesIO:
        payload = storage.objects[url.removeprefix(download_prefix)]
        if if_match and if_match != etag_of(payload):
            raise MaterializeError("ETag mismatch")
        return io.BytesIO(payload)

    def put_stream(url: str, stream: BinaryIO, size_bytes: int) -> int:
        payload = stream.read()
        assert len(payload) == size_bytes
        storage.objects[url.removeprefix(upload_prefix)] = payload
        return 200

    monkeypatch.setattr("worker.material_fetch._open_download", open_download)
    monkeypatch.setattr("worker.bundle_fetch._open_download", open_download)
    monkeypatch.setattr("worker.resource_fetch._open_download", open_download)
    monkeypatch.setattr("worker.artifact.upload._put_stream", put_stream)


def _publish_workflow(job_db: Any) -> None:
    codes = NodeCodeService(job_db)
    for node_key, code in (("prepare", PLANNING_CODE), ("consume", CONSUME_CODE)):
        codes.save_draft(TARGET_WS, TARGET_WS, node_key, code, "user:test")
        codes.publish(TARGET_WS, TARGET_WS, node_key)
    definition = workflow_definition_from_dict(
        {
            "key": TARGET_WS,
            "label": "Package share remote Worker",
            "nodes": {
                "start": {
                    "type": "start",
                    "accepted_item_types": ["material", "bundle"],
                    "run_expansion": {"node": "prepare", "artifact": "run_items.json"},
                },
                "prepare": {"type": "code", "outputs": ["run_items.json"]},
                "consume": {"type": "code", "outputs": ["output.bin", "proof.json"]},
            },
            "edges": [
                {"source": "start", "target": "prepare"},
                {"source": "start", "target": "consume"},
            ],
        }
    )
    WorkflowRevisionService(job_db).publish_workspace_revision(TARGET_WS, definition)


def _share_source_package(job_db: Any, settings: Any, storage: Any):
    package, source_jobs, _ = ready_package(
        job_db,
        settings,
        storage,
        [SOURCE_PAYLOAD],
        source_workspace_id=SOURCE_WS,
        target_workspace_id=TARGET_WS,
    )
    shares = PackageSharesService(job_db, storage)
    receipt = shares.share(
        SOURCE_WS,
        int(package["package_id"]),
        target_workspace_id=TARGET_WS,
        idempotency_key="remote-worker-share",
        created_by="user:test",
    )
    assert receipt["status"] == "ready"
    return package, source_jobs[0], receipt, shares


def _manifest_item(receipt: dict[str, Any], source_job: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "material",
        "material_id": str(receipt["manifest_material_id"]),
        "params": {
            "source_job_ids": [str(source_job["id"])],
            "variants": ["remote-worker"],
        },
    }


def _register_worker(client: TestClient) -> _WorkerHttpClient:
    worker = _WorkerHttpClient(client)
    credential = issue_scoped_token(client, TARGET_WS)
    registered = worker.register(
        {
            "worker_id": WORKER_ID,
            "name": WORKER_ID,
            "runtimes": [],
            "models": [],
            "max_concurrency": 1,
            "max_code_concurrency": 2,
        },
        [credential],
    )
    assert registered["allowed_workspaces"] == [TARGET_WS]
    assert worker.token
    return worker


def _enqueue_node(
    app: Any,
    dispatch: CodeDispatchService,
    job: dict[str, Any],
    node_key: str,
    code_text: str,
) -> None:
    definition = definition_from_job_snapshot(job)
    assert definition is not None
    node = definition.nodes[node_key]
    job_dir = resolve_job_dir(job, app.state.settings.jobs_dir)
    job_dir.mkdir(parents=True, exist_ok=True)
    assert dispatch.enqueue(
        capability=node.capability,
        capability_config=CodeCapabilityConfig(timeout_seconds=30, sandbox_network=False),
        workspace=app.state.job_db.get_workspace(TARGET_WS),
        job=job,
        workflow_key=TARGET_WS,
        node=node,
        job_dir=job_dir,
        log_path=job_log_dir(app.state.settings.logs_dir) / f"{job['id']}-{node_key}.log",
        inputs=(),
        code_text=code_text,
        custom_code=True,
        config={},
        secret_config={},
        execution_generation=int(job["execution_generation"]),
    )


def _run_claimed_node(
    app: Any,
    worker: _WorkerHttpClient,
    work_root: Path,
    job: dict[str, Any],
    node_key: str,
) -> tuple[dict[str, Any], dict[str, bytes]]:
    claims = worker.claim_batch(WORKER_ID, limit=1, agent_limit=0, code_limit=1)
    assert len(claims) == 1
    claim = claims[0]
    assert claim["job_id"] == str(job["id"])
    assert claim["node_key"] == node_key
    assert claim["kind"] == "code"
    task = execute_code(
        worker,
        claim,
        work_root / claim["execution_id"],
        {"job_id": str(job["id"]), "node_key": node_key},
        threading.Semaphore(2),
        threading.Event(),
        1,
        threading.Event(),
        SimpleNamespace(proc_ref={}),
        ExecutionStatusReporter(None),
    )
    assert task is not None and task.code_result is not None
    assert task.code_result["status"] == "completed", task.code_result["error_message"]
    worker_outputs = {
        name: (task.execution_dir / "job" / name).read_bytes() for name in task.expected_outputs
    }
    queue = UploadQueue(
        worker,
        ExecutionStatusReporter(None),
        max_concurrency=1,
        heartbeat_interval=1,
    )
    previous_reports = len(worker.result_statuses)
    queue.submit(task)
    try:
        assert task.delivery_done.wait(30), "Worker result delivery did not finish"
    finally:
        queue.shutdown()
    assert worker.result_statuses[previous_reports:] == [204]
    with app.state.job_db.read() as conn:
        request = conn.execute(
            "select state, worker_id from agent_execution_requests where execution_id=%s",
            (claim["execution_id"],),
        ).fetchone()
    assert request["state"] == "done"
    assert request["worker_id"] == WORKER_ID
    return claim, worker_outputs


def _remote_node(
    app: Any,
    dispatch: CodeDispatchService,
    worker: _WorkerHttpClient,
    work_root: Path,
    job: dict[str, Any],
    node_key: str,
    code_text: str,
) -> tuple[dict[str, Any], dict[str, bytes]]:
    _enqueue_node(app, dispatch, job, node_key, code_text)
    return _run_claimed_node(app, worker, work_root, job, node_key)


def test_package_share_manifest_executes_on_remote_worker_and_returns_exact_bytes(
    job_db, app_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = app_factory()
    app.state.workspace_worker_control.resume(TARGET_WS)
    storage = FakeObjectStorage()
    app.state.job_artifact_objects.storage = storage
    app.state.materials_service.storage = storage
    job_db = app.state.job_db
    settings = app.state.settings
    package, source_job, receipt, shares = _share_source_package(job_db, settings, storage)
    with job_db.read() as conn:
        package_row = conn.execute(
            "select kind, status from workspace_packages where id=%s",
            (package["package_id"],),
        ).fetchone()
        manifest_row = conn.execute(
            "select content_hash, storage_key from materials where id=%s and workspace_id=%s",
            (receipt["manifest_material_id"], TARGET_WS),
        ).fetchone()
    assert package_row == {"kind": "immutable", "status": "ready"}
    manifest_bytes = storage.objects[manifest_row["storage_key"]]
    manifest_document = json.loads(manifest_bytes)
    assert manifest_document["share_id"] == receipt["id"]
    assert manifest_document["source_package_id"] == package["package_id"]
    assert hashlib.sha256(manifest_bytes).hexdigest() == manifest_row["content_hash"]
    (source_item,) = job_db.list_release_package_items(package["package_id"], ready_only=True)
    assert source_item["content_hash"] == SOURCE_HASH
    assert storage.objects[source_item["storage_key"]] == SOURCE_PAYLOAD
    _publish_workflow(job_db)
    run_service = RunService(job_db, settings, materials_service=app.state.materials_service)
    accepted = run_service.create_run_async(
        TARGET_WS,
        workflow_key=TARGET_WS,
        items=[_manifest_item(receipt, source_job)],
        created_by="user:test",
    )
    run_id = str(accepted["run"]["id"])
    batch = job_db.get_run_batch(run_id)
    planning_job = job_db.get_job(str(batch["planning_job_id"]))
    _fake_velites(tmp_path, monkeypatch)
    _install_object_channel(monkeypatch, storage)
    dispatch = CodeDispatchService(
        settings,
        app.state.agent_broker,
        app.state.artifact_store,
        job_db,
    )
    client = TestClient(app)
    try:
        worker = _register_worker(client)
        planning_claim, planning_outputs = _remote_node(
            app,
            dispatch,
            worker,
            tmp_path / "worker-root",
            planning_job,
            "prepare",
            PLANNING_CODE,
        )
        planning_material = planning_claim["manifest"]["runtime_context"]["material"]
        assert planning_material["material_id"] == receipt["manifest_material_id"]
        assert planning_material["content_hash"] == manifest_row["content_hash"]
        assert json.loads(planning_outputs["run_items.json"])["items"] == [
            {
                "source_job_id": str(source_job["id"]),
                "params": {"variant": "remote-worker", "ordinal": 0},
            }
        ]
        planning_job = job_db.get_job(str(planning_job["id"]))
        assert planning_job["status"] == "paused"
        assert planning_job["pause_reason"] == "target_reached"
        feeder = RunBatchFeeder(
            job_db,
            settings,
            materials_service=app.state.materials_service,
        )
        assert feeder.consume_once() is True
        assert job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation"
        run_service.resume_run_batch(TARGET_WS, run_id)
        drain_feeder(feeder)
        with job_db.read() as conn:
            rows = conn.execute("select * from jobs where run_id=%s", (run_id,)).fetchall()
        assert len(rows) == 1
        target_job = dict(rows[0])
        _remote_node(
            app,
            dispatch,
            worker,
            tmp_path / "worker-root",
            target_job,
            "prepare",
            PLANNING_CODE,
        )
        consume_claim, worker_outputs = _remote_node(
            app,
            dispatch,
            worker,
            tmp_path / "worker-root",
            target_job,
            "consume",
            CONSUME_CODE,
        )
        material = consume_claim["manifest"]["runtime_context"]["material"]
        assert material["kind"] == "bundle"
        assert len(material["entries"]) == 1
        assert material["entries"][0]["content_hash"] == SOURCE_HASH
        assert material["entries"][0]["download_url"].startswith("https://s3.test/download/")
        assert worker_outputs["output.bin"] == SOURCE_PAYLOAD
        assert len(worker.bundle_downloads) == 3
    finally:
        client.close()

    target_job = job_db.get_job(str(target_job["id"]))
    assert target_job["status"] == "completed"
    assert job_db.get_job_node(str(target_job["id"]), "prepare")["status"] == "completed"
    assert job_db.get_job_node(str(target_job["id"]), "consume")["status"] == "completed"
    host_job_dir = resolve_job_dir(target_job, settings.jobs_dir)
    assert (host_job_dir / "output.bin").read_bytes() == SOURCE_PAYLOAD
    assert (host_job_dir / "proof.json").read_bytes() == worker_outputs["proof.json"]
    proof = json.loads(worker_outputs["proof.json"])
    assert proof == {
        "content_hash": SOURCE_HASH,
        "target_bundle_id": json.loads(target_job["input_json"])["bundle_id"],
        "params": {"variant": "remote-worker", "ordinal": 0},
    }
    for name, expected in worker_outputs.items():
        row = app.state.job_artifact_objects.row_for_node(str(target_job["id"]), "consume", name)
        assert row is not None
        assert row["content_hash"] == hashlib.sha256(expected).hexdigest()
        with app.state.job_artifact_objects.open_stream(row) as stream:
            assert stream.read() == expected

    lineage = RunExpansionService(run_service).input_sources(TARGET_WS, str(target_job["id"]))
    assert lineage["item_index"] == 0
    (source,) = lineage["sources"]
    assert source["source_workspace_id"] == SOURCE_WS
    assert source["source_package_id"] == package["package_id"]
    assert source["source_package_item_id"] == source_item["id"]
    assert source["source_job_id"] == str(source_job["id"])
    assert source["source_workflow_revision_id"] == source_item["workflow_revision_id"]
    assert source["source_node_key"] == "produce"
    assert source["source_artifact_name"] == "result.json"
    assert source["source_artifact_version"] == source_item["artifact_version"]
    assert source["source_content_hash"] == SOURCE_HASH
    assert source["target_content_hash"] == SOURCE_HASH
    assert source["target_bundle_id"] == json.loads(target_job["input_json"])["bundle_id"]
    provenance = shares.provenance(TARGET_WS, source["target_material_id"])
    match = next(row for row in provenance if row["source_id"] == source_item["id"])
    assert match["source_kind"] == "release_package_item"
    assert match["source_version"] == source_item["artifact_version"]
    assert match["details"]["source_package_id"] == package["package_id"]
    assert match["details"]["source_job_id"] == str(source_job["id"])


def test_package_share_manifest_hash_mismatch_is_rejected_before_target_job(
    job_db, settings
) -> None:
    storage = FakeObjectStorage()
    _package, source_job, receipt, _shares = _share_source_package(job_db, settings, storage)
    _publish_workflow(job_db)
    with job_db.read() as conn:
        manifest = conn.execute(
            "select storage_key from materials where id=%s and workspace_id=%s",
            (receipt["manifest_material_id"], TARGET_WS),
        ).fetchone()
    original = storage.objects[manifest["storage_key"]]
    corrupted = original.replace(b": ", b":", 1) + b" "
    assert len(corrupted) == len(original)
    assert corrupted != original
    assert json.loads(corrupted) == json.loads(original)
    storage.objects[manifest["storage_key"]] = corrupted
    run_service = RunService(
        job_db,
        settings,
        materials_service=MaterialsService(job_db, storage),
    )

    with pytest.raises(ConflictError, match="frozen identity"):
        run_service.create_run_async(
            TARGET_WS,
            workflow_key=TARGET_WS,
            items=[_manifest_item(receipt, source_job)],
            created_by="user:test",
        )

    assert run_service.list_runs(TARGET_WS) == []
    with job_db.read() as conn:
        count = conn.execute(
            "select count(*) as count from jobs where workspace_id=%s", (TARGET_WS,)
        ).fetchone()
    assert count["count"] == 0
