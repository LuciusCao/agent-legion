"""#1614 quality replay of one ordinary material through the real dispatch chain."""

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

from server.app.agent_broker import AgentExecutionBroker, AgentExecutionRequest
from server.app.agent_broker.artifact_object_block import inject_artifact_object_block
from server.app.agent_broker.dispatch import AgentDispatchService
from server.app.agent_catalog import AgentDefinition
from server.app.agent_control.registry import AgentWorkerRegistry
from server.app.jobs.storage_layout import job_storage_dir
from server.app.services.agent_node_profile_types import PROFILE_SOURCE_NODE
from server.app.services.artifact_store import ArtifactStore
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.quality_replays import QualityReplayService
from server.app.services.workflow_revision_format import definition_hash, serialize_definition
from server.app.settings import Settings
from server.app.workflow_worker.agent_claim import claim_agent_node
from server.app.workflow_worker.state import WorkflowWorkerState
from server.app.workflows.revision_format import definition_from_job_snapshot
from server.app.workflows.schema import (
    WorkflowDefinition,
    WorkflowEdge,
    WorkflowIntake,
    WorkflowNode,
    WorkflowNodeExecution,
    WorkflowNodeSkill,
)
from shared.material_cache import MaterializeError
from shared.protocol import AGENT_MATERIAL_PROTOCOL_VERSION
from tests.fakes.storage import FakeObjectStorage, etag_of
from tests.postgres_support import TEST_DATABASE_URL
from worker.execution.prepare import prepare_execution

pytestmark = pytest.mark.full_gate

REPO_ROOT = Path(__file__).resolve().parents[2]
VELITES_BINARY = REPO_ROOT / "velites" / "target" / "debug" / "velites"
WORKSPACE_ID = "ws-agent-material-replay"
PAYLOAD = b"real-replay-material" * 10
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


def _definition() -> WorkflowDefinition:
    start = WorkflowNode(
        key="_start",
        label="Start",
        capability="",
        node_type="start",
        accepted_item_types=("material",),
    )
    review = WorkflowNode(
        key="review",
        label="Review",
        capability="review",
        node_type="agent",
        material=True,
        outputs=["answer.json"],
        skill=WorkflowNodeSkill(key="demo/review", ref="local"),
        execution=WorkflowNodeExecution(runtime="velites", provider="stub", model="stub"),
    )
    return WorkflowDefinition(
        key=WORKSPACE_ID,
        label="Material replay",
        intake=WorkflowIntake(),
        nodes={"_start": start, "review": review},
        edges=[WorkflowEdge(source="_start", target="review")],
        schema_version=2,
    )


def _agent_definition() -> AgentDefinition:
    return AgentDefinition(
        capability="review", runtime="velites", skill="demo/review", tools=("read", "write")
    )


def _seed_original_job(job_db, broker: AgentExecutionBroker) -> dict[str, Any]:
    definition = _definition()
    snapshot = serialize_definition(definition)
    original = job_db.create_job(
        workflow_key=WORKSPACE_ID,
        source_type="question",
        source_id="mat-replay",
        run_id="",
        title="Material replay",
        node_keys=list(definition.executable_nodes),
        workspace_id=WORKSPACE_ID,
        workflow_revision_id="rev-material-replay",
        workflow_version=1,
        workflow_definition_hash=definition_hash(snapshot),
        workflow_definition_snapshot_json=snapshot,
    )
    original_id = str(original["id"])
    with job_db.connect() as conn:
        conn.execute(
            "update jobs set input_json=%s where id=%s",
            (json.dumps({"type": "material", "material_id": "mat-replay"}), original_id),
        )
        conn.execute(
            "update job_nodes set status='completed', finished_at=current_timestamp where job_id=%s",
            (original_id,),
        )
        run = conn.execute(
            "insert into node_runs(job_id, node_key, status, skill_version)"
            " values (%s, 'review', 'completed', 'local@000000000000') returning id",
            (original_id,),
        ).fetchone()
        conn.execute(
            "insert into quality_sample_batches(id, workspace_id, name, sample_size)"
            " values ('batch-replay', %s, 'batch', 10)",
            (WORKSPACE_ID,),
        )
        conn.execute(
            "insert into quality_sample_items(id, batch_id, node_run_id, job_id, node_key, capability)"
            " values ('item-replay', 'batch-replay', %s, %s, 'review', 'review')",
            (run["id"], original_id),
        )
    execution_id = broker.enqueue(
        AgentExecutionRequest(
            workspace_id=WORKSPACE_ID,
            job_id=original_id,
            workflow_key=WORKSPACE_ID,
            node_key="review",
            agent_id="review",
            agent_definition_hash="original-profile",
            manifest={
                "skill_commit": "0" * 40,
                "skill_version": "local@000000000000",
                "execution": {"provider": "stub", "model": "stub"},
            },
            execution_id="original-replay-execution",
            profile_source=PROFILE_SOURCE_NODE,
            runtime="velites",
            requires_labels={},
        )
    )
    assert execution_id == "original-replay-execution"
    with job_db.connect() as conn:
        conn.execute(
            "update agent_execution_requests set state='done', node_run_id=%s,"
            " finished_at=current_timestamp where execution_id='original-replay-execution'",
            (int(run["id"]),),
        )
    return original


def _dispatch_replay(
    service: AgentDispatchService,
    job_db,
    replay: dict[str, Any],
    settings: Settings,
) -> None:
    copy_job = job_db.get_job(str(replay["replay_job_id"]))
    assert copy_job is not None
    definition = definition_from_job_snapshot(copy_job)
    assert definition is not None
    node = definition.nodes["review"]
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
        copy_job,
        node,
        job_storage_dir(settings.jobs_dir, WORKSPACE_ID, str(copy_job["id"])),
        settings.logs_dir / "replay.log",
        (),
        node.key,
        WORKSPACE_ID,
        profile_source=PROFILE_SOURCE_NODE,
    )
    assert claimed is True and failures == []


def _claim_and_prepare(
    broker: AgentExecutionBroker,
    objects: JobArtifactObjectStore,
    tmp_path: Path,
    execution_id: str,
):
    claim = broker.claim("worker-v9")
    assert claim is not None
    inject_artifact_object_block(
        objects, claim.manifest, worker_protocol_version=AGENT_MATERIAL_PROTOCOL_VERSION
    )
    descriptor = claim.manifest["material_download"]
    assert descriptor["material_id"] == "mat-replay"
    assert descriptor["content_hash"] == HASH
    assert descriptor["size_bytes"] == len(PAYLOAD)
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


def test_quality_replay_preserves_material_and_generation_drift_fails_closed(
    tmp_path: Path, job_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _velites_binary()
    storage = FakeObjectStorage(objects={STORAGE_KEY: PAYLOAD})
    with job_db.connect() as conn:
        conn.execute(
            "insert into workspaces(id, name) values (%s, 'AgentMaterialReplay')"
            " on conflict(id) do nothing",
            (WORKSPACE_ID,),
        )
        conn.execute(
            "insert into materials(id, workspace_id, content_hash, filename, content_type,"
            " size_bytes, storage_key, status, created_by, object_etag) values"
            " ('mat-replay', %s, %s, 'notes.txt', 'text/plain', %s, %s, 'ready', 'user-1', %s)",
            (WORKSPACE_ID, HASH, len(PAYLOAD), STORAGE_KEY, etag_of(PAYLOAD)),
        )
    settings = _settings(tmp_path)
    bundle_dir = tmp_path / "bundles"
    bundle_dir.mkdir()
    broker = AgentExecutionBroker(TEST_DATABASE_URL, bundle_dir=bundle_dir, data_dir=tmp_path)
    original = _seed_original_job(job_db, broker)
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

    downloads: list[dict[str, str]] = []

    def _open_worker(url: str, *, if_match: str = "") -> io.BytesIO:
        downloads.append({"url": url, "if_match": if_match})
        key = url.removeprefix("https://s3.test/download/").split("?", 1)[0]
        return io.BytesIO(storage.objects[key])

    monkeypatch.setattr("worker.material_fetch._open_download", _open_worker)
    AgentWorkerRegistry(TEST_DATABASE_URL).issue_token(
        worker_id="worker-v9",
        name="worker-v9",
        runtimes=["velites"],
        models=[{"runtime": "velites", "provider": "stub", "model": "stub"}],
        max_concurrency=10,
        protocol_version=AGENT_MATERIAL_PROTOCOL_VERSION,
    )

    replay_service = QualityReplayService(job_db)
    replay = replay_service.create_replay(WORKSPACE_ID, "item-replay", created_by="user:test")
    copy_job = job_db.get_job(str(replay["replay_job_id"]))
    assert copy_job is not None and copy_job["id"] != original["id"]
    assert json.loads(str(copy_job["input_json"])) == {
        "type": "material",
        "material_id": "mat-replay",
    }
    _dispatch_replay(service, job_db, replay, settings)
    claim, prepared, execution_dir = _claim_and_prepare(broker, objects, tmp_path, "exec-replay-1")
    assert claim.manifest["material_input"]["material_id"] == "mat-replay"
    assert claim.manifest["material_input"]["sha256"] == HASH
    assert claim.manifest["material_input"]["size_bytes"] == len(PAYLOAD)
    proc, material_path = _run_velites(binary, prepared, execution_dir, tmp_path)
    assert proc.returncode == 0, proc.stderr[-1000:] + proc.stdout[-1000:]
    assert material_path.read_bytes() == PAYLOAD
    assert (execution_dir / "job" / "answer.json").read_text() == '{"ok":true}'
    assert len(downloads) == 1 and downloads[0]["if_match"] == etag_of(PAYLOAD)

    with job_db.connect() as conn:
        conn.execute("update jobs set status='completed' where id=%s", (copy_job["id"],))
        conn.execute(
            "update job_nodes set status='completed', finished_at=current_timestamp where job_id=%s",
            (copy_job["id"],),
        )
    replay_service.list_replays(WORKSPACE_ID, "item-replay")
    second = replay_service.create_replay(WORKSPACE_ID, "item-replay", created_by="user:test")
    _dispatch_replay(service, job_db, second, settings)
    with job_db.connect() as conn:
        conn.execute("update materials set upload_generation=1 where id='mat-replay'")
    with pytest.raises(MaterializeError, match="identity changed.*upload_generation"):
        _claim_and_prepare(broker, objects, tmp_path, "exec-replay-2")
    assert len(downloads) == 1, "generation drift must fail before another material download"
