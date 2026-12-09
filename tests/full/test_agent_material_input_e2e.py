"""#1614 real Host dispatch -> Worker claim/prepare -> velites material read."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from server.app.agent_broker import AgentExecutionBroker
from server.app.agent_broker.artifact_object_block import inject_artifact_object_block
from server.app.agent_broker.dispatch import AgentDispatchService
from server.app.agent_control.registry import AgentWorkerRegistry
from server.app.executors.leases import ExecutorLeaseRepository
from server.app.executors.models import ExecutionResult
from server.app.jobs.storage_layout import job_storage_dir
from server.app.services.agent_node_profile_types import PROFILE_SOURCE_NODE
from server.app.services.artifact_store import ArtifactStore
from server.app.services.job_artifact_mutation import JobArtifactMutationService
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_rerun import JobRerunService
from server.app.services.job_workflow_upgrade_diff import compute_inherit_reset_nodes
from server.app.services.material_cache import material_runtime_block
from server.app.settings import Settings
from server.app.workflow_worker.agent_claim import claim_agent_node
from server.app.workflow_worker.state import WorkflowWorkerState
from server.app.workflows.revision_format import definition_from_job_snapshot, serialize_definition
from server.app.workflows.schema import (
    WorkflowDefinition,
    WorkflowEdge,
    WorkflowIntake,
    WorkflowNode,
    WorkflowNodeExecution,
    WorkflowNodeSkill,
)
from shared.material_cache import MATERIALS_CACHE_DIRNAME
from shared.protocol import AGENT_MATERIAL_PROTOCOL_VERSION
from tests.fakes.storage import FakeObjectStorage, etag_of
from tests.helpers.agent_worker_api import insert_job_rows
from tests.postgres_support import TEST_DATABASE_URL
from worker.execution.prepare import prepare_execution

pytestmark = pytest.mark.full_gate

REPO_ROOT = Path(__file__).resolve().parents[2]
VELITES_BINARY = REPO_ROOT / "velites" / "target" / "debug" / "velites"
WORKSPACE_ID = "ws-agent-material-e2e"
PAYLOAD = b"real-host-worker-material" * 10
HASH = hashlib.sha256(PAYLOAD).hexdigest()
STORAGE_KEY = f"{WORKSPACE_ID}/{HASH}/v2g0/notes.txt"


def _velites_binary() -> Path:
    if VELITES_BINARY.is_file():
        return VELITES_BINARY
    cargo = shutil.which("cargo")
    if cargo is None:
        pytest.skip("no prebuilt velites binary and cargo is unavailable")
    proc = subprocess.run(
        [cargo, "build", "--manifest-path", str(REPO_ROOT / "velites" / "Cargo.toml")],
        capture_output=True,
        text=True,
        timeout=900,
    )
    if proc.returncode != 0 or not VELITES_BINARY.is_file():
        pytest.skip(f"velites build failed: {proc.stderr[-400:]}")
    return VELITES_BINARY


class _LocalSkillManager:
    def __init__(self, skill_root: Path) -> None:
        self.skill_root = skill_root

    def checkout_skill(self, skill: str, _execution_id: str, ref: str | None = None):
        return self.skill_root / skill, "0" * 40, f"{ref or 'local'}@{'0' * 12}"

    def checkout_skill_commit(self, skill: str, _execution_id: str, _commit: str) -> Path:
        return self.skill_root / skill

    def cleanup_execution(self, _execution_id: str) -> None:
        return None


class _BundleClient:
    def __init__(self, bundle: Path) -> None:
        self.bundle = bundle

    def download(self, _url: str, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(self.bundle.read_bytes())


def _settings(tmp_path: Path) -> Settings:
    data = tmp_path / "host-data"
    return Settings(
        root_dir=tmp_path,
        data_dir=data,
        videos_dir=data / "videos",
        logs_dir=data / "logs",
        packages_dir=data / "packages",
        jobs_dir=data / "jobs",
        config={},
    )


def _node() -> WorkflowNode:
    return WorkflowNode(
        key="review",
        label="Review",
        capability="review",
        node_type="agent",
        material=True,
        outputs=["answer.json"],
        skill=WorkflowNodeSkill(key="demo/review", ref="local"),
        execution=WorkflowNodeExecution(runtime="velites", provider="stub", model="stub"),
    )


def _workflow_definition() -> WorkflowDefinition:
    start = WorkflowNode(
        key="_start",
        label="Start",
        capability="",
        node_type="start",
        accepted_item_types=("material",),
    )
    return WorkflowDefinition(
        key=WORKSPACE_ID,
        label="Material run",
        intake=WorkflowIntake(),
        nodes={"_start": start, "review": _node()},
        edges=[WorkflowEdge(source="_start", target="review")],
        schema_version=2,
    )


def _insert(job_db, job_id: str) -> None:
    insert_job_rows(
        job_db,
        job_id=job_id,
        node_key="review",
        limit=10,
        workspace_id=WORKSPACE_ID,
        agent_id="material-reviewer",
    )
    with job_db.connect() as conn:
        conn.execute(
            "update jobs set input_json=%s, workflow_definition_snapshot_json=%s where id=%s",
            (
                json.dumps({"type": "material", "material_id": "mat-e2e"}),
                serialize_definition(_workflow_definition()),
                job_id,
            ),
        )


def _enqueue(
    service: AgentDispatchService,
    job_db,
    job_id: str,
    settings: Settings,
    execution_generation: int = 0,
) -> None:
    with job_db.connect() as conn:
        row = conn.execute("select * from jobs where id=%s", (job_id,)).fetchone()
    job_dir = job_storage_dir(settings.jobs_dir, WORKSPACE_ID, job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    definition = definition_from_job_snapshot(dict(row))
    assert definition is not None
    failures: list[str] = []
    worker = SimpleNamespace(
        agent_dispatch=service,
        job_db=job_db,
        state=WorkflowWorkerState(),
        leases=SimpleNamespace(fail_without_lease=lambda _req, message: failures.append(message)),
    )
    claimed = claim_agent_node(
        worker,
        {"id": WORKSPACE_ID},
        dict(row),
        definition.nodes["review"],
        job_dir,
        settings.logs_dir / f"{job_id}.log",
        (),
        "material-reviewer",
        WORKSPACE_ID,
        execution_generation=execution_generation,
        profile_source=PROFILE_SOURCE_NODE,
    )
    assert claimed is True and failures == []


def _complete_and_rerun(
    rerun_service: JobRerunService,
    broker: AgentExecutionBroker,
    job_db,
    claim: Any,
    original_row: dict[str, Any],
    expected_generation: int,
) -> None:
    job_id = str(original_row["id"])
    assert broker.release_slot(claim.execution_id, "worker-v9", claim.lease_id)
    assert rerun_service.lease_repo.finish(
        claim.lease_id, ExecutionResult(status="completed", exit_code=0)
    )
    assert (
        broker.mark_done(
            claim.execution_id,
            "worker-v9",
            claim.lease_id,
            {"status": "completed"},
        )
        == claim.lease_id
    )

    result = rerun_service.rerun(WORKSPACE_ID, job_id, "review")
    assert result["status"] == "succeeded"
    with job_db.connect() as conn:
        row = dict(conn.execute("select * from jobs where id=%s", (job_id,)).fetchone())
    assert row["execution_generation"] == expected_generation
    assert row["input_json"] == original_row["input_json"]
    assert (
        row["workflow_definition_snapshot_json"]
        == original_row["workflow_definition_snapshot_json"]
    )


def _claim_and_prepare(
    broker: AgentExecutionBroker,
    objects: JobArtifactObjectStore,
    tmp_path: Path,
    execution_id: str,
) -> tuple[Any, Any, Path]:
    claim = broker.claim("worker-v9")
    assert claim is not None
    inject_artifact_object_block(
        objects,
        claim.manifest,
        worker_protocol_version=AGENT_MATERIAL_PROTOCOL_VERSION,
    )
    descriptor = claim.manifest["material_download"]
    assert descriptor["download_url"].startswith("https://s3.test/download/")
    bundle = broker.bundle_dir / claim.manifest["bundle_name"]
    execution_dir = tmp_path / "worker-root" / execution_id
    prepared = prepare_execution(
        _BundleClient(bundle),
        {
            "execution_id": claim.execution_id,
            "lease_id": claim.lease_id,
            "node_key": claim.node_key,
            "bundle_url": "/bundle",
            "manifest": claim.manifest,
        },
        execution_dir,
        threading.Semaphore(1),
    )
    return claim, prepared, execution_dir


def _run_velites(binary: Path, prepared: Any, execution_dir: Path, tmp_path: Path):
    command = list(prepared.command)
    command[0] = str(binary)
    material_path = Path(command[command.index("--material") + 1])
    fixture = tmp_path / f"fixture-{execution_dir.name}.json"
    fixture.write_text(
        json.dumps(
            {
                "responses": [
                    {
                        "content": [
                            {
                                "type": "toolCall",
                                "name": "read",
                                "arguments": {"path": str(material_path)},
                            }
                        ]
                    },
                    {
                        "content": [
                            {
                                "type": "toolCall",
                                "name": "write",
                                "arguments": {"path": "answer.json", "content": '{"ok":true}'},
                            }
                        ]
                    },
                    {"content": [{"type": "text", "text": "done"}], "stopReason": "stop"},
                ]
            }
        ),
        encoding="utf-8",
    )
    command[1:1] = ["--stub-fixture", str(fixture)]
    proc = subprocess.run(
        command,
        cwd=execution_dir / "job",
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=120,
    )
    return proc, material_path


def test_host_worker_rerun_cache_identity_mixed_version_and_poison_e2e(
    tmp_path: Path, job_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _velites_binary()
    storage = FakeObjectStorage(objects={STORAGE_KEY: PAYLOAD})
    with job_db.connect() as conn:
        conn.execute(
            "insert into workspaces(id, name) values (%s, 'AgentMaterialE2E')"
            " on conflict(id) do nothing",
            (WORKSPACE_ID,),
        )
        conn.execute(
            "insert into materials(id, workspace_id, content_hash, filename, content_type,"
            " size_bytes, storage_key, status, created_by, object_etag) values"
            " ('mat-e2e', %s, %s, 'notes.txt', 'text/plain', %s, %s, 'ready', 'user-1', %s)",
            (WORKSPACE_ID, HASH, len(PAYLOAD), STORAGE_KEY, etag_of(PAYLOAD)),
        )
    settings = _settings(tmp_path)
    bundle_dir = tmp_path / "bundles"
    bundle_dir.mkdir()
    broker = AgentExecutionBroker(TEST_DATABASE_URL, bundle_dir=bundle_dir, data_dir=tmp_path)
    service = AgentDispatchService(
        settings, broker, ArtifactStore(tmp_path / "cas", TEST_DATABASE_URL)
    )
    skill_dir = tmp_path / "skills" / "demo" / "review"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# review", encoding="utf-8")
    (skill_dir / "references").mkdir()
    (skill_dir / "references" / "output-contract.md").write_text("# outputs", encoding="utf-8")
    (skill_dir / "scripts").mkdir()
    (skill_dir / "scripts" / "validate_output.py").write_text("pass\n", encoding="utf-8")
    service.skill_manager = _LocalSkillManager(tmp_path / "skills")
    service.artifact_store.material_storage = storage
    service.enqueue_pool = SimpleNamespace(submit=lambda fn: (fn(), True)[1])
    objects = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    rerun_service = JobRerunService(
        job_db,
        ExecutorLeaseRepository(job_db, data_dir=settings.data_dir),
        settings,
        JobArtifactMutationService(settings.jobs_dir),
    )

    downloads: list[dict[str, str]] = []

    def _open_worker(url: str, *, if_match: str = "") -> io.BytesIO:
        downloads.append({"url": url, "if_match": if_match})
        key = url.removeprefix("https://s3.test/download/").split("?", 1)[0]
        return io.BytesIO(storage.objects[key])

    monkeypatch.setattr("worker.material_fetch._open_download", _open_worker)
    registry = AgentWorkerRegistry(TEST_DATABASE_URL)
    for worker_id, protocol in (("worker-v8", 8), ("worker-v9", 9)):
        registry.issue_token(
            worker_id=worker_id,
            name=worker_id,
            runtimes=["velites"],
            models=[{"runtime": "velites", "provider": "stub", "model": "stub"}],
            max_concurrency=10,
            protocol_version=protocol,
        )

    _insert(job_db, "job-e2e-1")
    _enqueue(service, job_db, "job-e2e-1", settings)
    with job_db.connect() as conn:
        frozen = json.loads(
            conn.execute(
                "select manifest_json from agent_execution_requests where job_id='job-e2e-1'"
            ).fetchone()["manifest_json"]
        )
    assert frozen["material_input"]["sha256"] == HASH
    assert "material_download" not in frozen
    assert PAYLOAD.decode() not in json.dumps(frozen)
    assert "download_url" not in json.dumps(frozen)
    assert storage.opened == 1
    host_cache = settings.data_dir / MATERIALS_CACHE_DIRNAME / HASH[:2] / HASH
    assert host_cache.is_file(), "Host must use the instance cache even for sharded job dirs"
    with job_db.connect() as conn:
        original_row = dict(conn.execute("select * from jobs where id='job-e2e-1'").fetchone())
    original_definition = definition_from_job_snapshot(original_row)
    assert original_definition is not None
    assert (
        compute_inherit_reset_nodes(original_definition, None, original_definition, None) == set()
    ), "unchanged material declarations must be inherited, not reset"
    code_block = material_runtime_block(
        job_db.dsn_identity,
        settings.data_dir / MATERIALS_CACHE_DIRNAME,
        WORKSPACE_ID,
        original_row,
        storage=storage,
    )
    assert code_block is not None and Path(code_block["path"]) == host_cache
    assert storage.opened == 1, "Agent and code materialization must share the same cache hit"
    assert broker.claim("worker-v8") is None, "a pre-feature Worker must leave the request queued"

    claim1, prepared1, exec1 = _claim_and_prepare(broker, objects, tmp_path, "exec-e2e-1")
    proc1, worker_path1 = _run_velites(binary, prepared1, exec1, tmp_path)
    assert proc1.returncode == 0, proc1.stderr[-1000:] + proc1.stdout[-1000:]
    assert worker_path1.read_bytes() == PAYLOAD
    assert (exec1 / "job" / "answer.json").read_text() == '{"ok":true}'
    read_end = next(
        json.loads(line)
        for line in proc1.stdout.splitlines()
        if line
        and (event := json.loads(line))["type"] == "tool_execution_end"
        and event["toolName"] == "read"
    )
    assert PAYLOAD.decode() in json.dumps(read_end)
    assert len(downloads) == 1
    assert downloads[0]["if_match"] == etag_of(PAYLOAD)
    assert claim1.manifest["material_input"] == frozen["material_input"]

    _complete_and_rerun(rerun_service, broker, job_db, claim1, original_row, 1)
    _enqueue(service, job_db, "job-e2e-1", settings, execution_generation=1)
    with job_db.connect() as conn:
        rerun_frozen = json.loads(
            conn.execute(
                "select manifest_json from agent_execution_requests"
                " where job_id='job-e2e-1' and execution_generation=1"
            ).fetchone()["manifest_json"]
        )
    assert rerun_frozen["material_input"] == frozen["material_input"]
    assert rerun_frozen["material_input"]["material_id"] == "mat-e2e"
    assert rerun_frozen["material_input"]["sha256"] == HASH
    assert rerun_frozen["material_input"]["size_bytes"] == len(PAYLOAD)
    assert storage.opened == 1, "the rerun Host dispatch must reuse its cache"
    claim2, prepared2, exec2 = _claim_and_prepare(broker, objects, tmp_path, "exec-e2e-2")
    assert claim2.manifest["material_input"] == frozen["material_input"]
    proc2, worker_path2 = _run_velites(binary, prepared2, exec2, tmp_path)
    assert proc2.returncode == 0, proc2.stderr[-1000:] + proc2.stdout[-1000:]
    assert PAYLOAD.decode() in proc2.stdout, "the rerun must really read the material"
    assert (exec2 / "job" / "answer.json").read_text() == '{"ok":true}'
    assert worker_path2 == worker_path1
    assert len(downloads) == 1, "the rerun Worker execution must reuse its cache"

    _complete_and_rerun(rerun_service, broker, job_db, claim2, original_row, 2)
    _enqueue(service, job_db, "job-e2e-1", settings, execution_generation=2)
    claim3, prepared3, exec3 = _claim_and_prepare(broker, objects, tmp_path, "exec-e2e-3")
    assert claim3.manifest["material_input"] == frozen["material_input"]
    worker_path1.write_bytes(b"x" * len(PAYLOAD))
    proc3, _ = _run_velites(binary, prepared3, exec3, tmp_path)
    assert proc3.returncode != 0, "a poisoned cache hit must fail before the Agent loop"
    assert "SHA-256" in proc3.stderr
    assert "agent_start" not in proc3.stdout
    assert len(downloads) == 1, "fail-closed verification must not hide poison by redownloading"
