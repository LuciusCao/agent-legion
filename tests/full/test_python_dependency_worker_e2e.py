"""Real Host and Worker imports from exact pure-Python shared-resource pins."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import stat
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from server.app.agent_broker import AgentExecutionBroker
from server.app.agent_broker.code_dispatch import CodeDispatchService
from server.app.agent_control.registry import AgentWorkerRegistry
from server.app.executors.code import CodeExecutor
from server.app.executors.contracts import CodeCapabilityConfig
from server.app.executors.models import ExecutionContext
from server.app.routes.agent_worker_claim_response import build_claim_response
from server.app.services.artifact_store import ArtifactStore
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.run_service import RunService
from shared import code_sandbox
from shared.material_bundle import bundle_address
from shared.protocol import (
    PYTHON_DEPENDENCY_PROTOCOL_VERSION,
    SHARED_RESOURCE_PROTOCOL_VERSION,
)
from shared.python_dependencies import python_dependency_cache_address
from tests.services.shared_resources.conftest import SOURCE_WS, TARGET_WS
from tests.services.shared_resources.python_dependency_helpers import (
    CODE_TEXT,
    create_python_job,
)
from worker.code_runner import execute_code
from worker.status import ExecutionStatusReporter

pytestmark = pytest.mark.full_gate
pytest_plugins = ("tests.services.shared_resources.conftest",)
REPO_ROOT = Path(__file__).resolve().parents[2]


class _WorkerClient:
    def __init__(self, bundle: Path, artifacts: dict[str, bytes] | None = None):
        self.bundle = bundle
        self.artifacts = artifacts or {}

    def download(self, url: str, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        if url.startswith("/api/artifacts/"):
            destination.write_bytes(self.artifacts[url.rsplit("/", 1)[-1]])
        else:
            destination.write_bytes(self.bundle.read_bytes())


def _collision_artifacts() -> dict[str, bytes]:
    return {
        "tiny_lib.py": (
            b"def answer():\n    return 0\n\n\ndef module_path():\n    return __file__\n"
        ),
        "tiny_dep/__init__.py": b"VALUE = 0\n",
    }


def _write_job_collisions(job_dir: Path) -> None:
    for name, payload in _collision_artifacts().items():
        target = job_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)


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


def _context(job, job_dir: Path, log_path: Path) -> ExecutionContext:
    return ExecutionContext(
        execution_id=f"host-{job_dir.name}",
        lease_id="",
        node_run_id=0,
        executor_id="code",
        workspace_id=TARGET_WS,
        job_id=str(job["id"]),
        workflow_key=TARGET_WS,
        node_key="prepare",
        capability="prepare",
        workspace={"id": TARGET_WS},
        job=job,
        job_dir=job_dir,
        log_path=log_path,
        inputs=(),
        expected_outputs=("result.txt",),
        node_code=CODE_TEXT,
    )


def _dependency_root(job_db, job, cache_root: Path) -> Path:
    pin = job_db.get_job_shared_resource_pins(str(job["id"]))[0]
    files_address = bundle_address(
        (str(file["sha256"]), str(file["path"])) for file in pin["files"]
    )
    address = python_dependency_cache_address(
        str(pin["manifest_hash"]),
        files_address,
        {"root": "python", "imports": ["tiny_dep", "tiny_lib"]},
    )
    return cache_root / address[:2] / address / "python"


def _assert_result(job_dir: Path, expected_answer: str, dependency_root: Path) -> None:
    answer, module_path, transitive_path = (
        (job_dir / "result.txt").read_text(encoding="utf-8").splitlines()
    )
    assert answer == expected_answer
    assert Path(module_path) == dependency_root / "tiny_lib" / "__init__.py"
    assert Path(transitive_path) == dependency_root / "tiny_dep.py"


def _run_host(
    executor: CodeExecutor,
    job,
    job_dir: Path,
    log_path: Path,
    expected_answer: str,
    dependency_root: Path,
) -> None:
    _write_job_collisions(job_dir)
    result = executor.execute(_context(job, job_dir, log_path))
    assert result.status == "completed", result.error_message
    _assert_result(job_dir, expected_answer, dependency_root)


def test_host_and_worker_execute_real_transitive_imports_with_exact_versions_and_cache(
    job_db,
    settings,
    shared_service,
    shared_materials,
    shared_storage,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id, original, _manifest, definition, _created = create_python_job(
        job_db, settings, shared_service, shared_materials, shared_storage
    )
    settings.root_dir = REPO_ROOT
    _fake_velites(tmp_path, monkeypatch)
    executor = CodeExecutor(
        repo_root=REPO_ROOT,
        job_db=job_db,
        materials_cache_root=tmp_path / "host-cache",
    )
    executor._object_storage = shared_storage
    executor._storage_probed = True
    monkeypatch.setattr(executor, "_upload_artifacts", lambda context, produced: None)

    host_v1_root = _dependency_root(job_db, original, tmp_path / "host-cache")
    _run_host(
        executor,
        original,
        tmp_path / "host-v1",
        tmp_path / "host-v1.log",
        "42",
        host_v1_root,
    )
    shared_service.select_version(
        TARGET_WS, resource_id, version=2, expected_revision=1, actor_id="editor"
    )
    second = RunService(job_db, settings, materials_service=shared_materials).create_run(
        TARGET_WS,
        workflow_key=TARGET_WS,
        items=[json.loads(original["input_json"])],
    )
    current = job_db.get_job(second["job_ids"][0])
    _run_host(
        executor,
        current,
        tmp_path / "host-v2",
        tmp_path / "host-v2.log",
        "43",
        _dependency_root(job_db, current, tmp_path / "host-cache"),
    )
    shared_service.revoke(SOURCE_WS, resource_id, target_workspace_id=TARGET_WS, actor_id="owner")
    _run_host(
        executor,
        original,
        tmp_path / "host-revoked-old-pin",
        tmp_path / "host-revoked-old-pin.log",
        "42",
        host_v1_root,
    )

    broker = AgentExecutionBroker(
        job_db.dsn_identity, data_dir=tmp_path, bundle_dir=tmp_path / "bundles"
    )
    artifacts = ArtifactStore(tmp_path / "artifacts", job_db.dsn_identity)
    dispatch = CodeDispatchService(settings, broker, artifacts, job_db)
    node = definition.nodes["prepare"]
    assert dispatch.enqueue(
        capability=node.capability,
        capability_config=CodeCapabilityConfig(timeout_seconds=30, sandbox_network=False),
        workspace={"id": TARGET_WS},
        job=original,
        workflow_key=TARGET_WS,
        node=node,
        job_dir=tmp_path / "dispatch-job",
        log_path=tmp_path / "logs" / "prepare.log",
        inputs=(),
        code_text=CODE_TEXT,
        custom_code=True,
        config={},
        secret_config={},
    )
    registry = AgentWorkerRegistry(job_db.dsn_identity)
    registry.issue_token(
        worker_id="worker-v7",
        name="worker-v7",
        runtimes=[],
        max_concurrency=1,
        max_code_concurrency=1,
        protocol_version=SHARED_RESOURCE_PROTOCOL_VERSION,
    )
    assert broker.claim("worker-v7") is None
    registry.issue_token(
        worker_id="worker-v8",
        name="worker-v8",
        runtimes=[],
        max_concurrency=1,
        max_code_concurrency=1,
        protocol_version=PYTHON_DEPENDENCY_PROTOCOL_VERSION,
    )
    claimed = broker.claim("worker-v8")
    assert claimed is not None
    response = build_claim_response(
        broker,
        settings,
        JobArtifactObjectStore(job_db, shared_storage),
        {"protocol_version": PYTHON_DEPENDENCY_PROTOCOL_VERSION},
        claimed,
    )
    claim = response.model_dump()
    descriptor = claim["manifest"]["runtime_context"]["shared_resources"]["pins"][0]
    assert descriptor["python_dependency"]["imports"] == ["tiny_dep", "tiny_lib"]
    assert "tiny_lib/__init__.py" not in json.dumps(claim["manifest"].get("config"))

    opened: list[str] = []

    def open_download(url: str, *, if_match: str = ""):
        opened.append(url)
        key = url.removeprefix("https://s3.test/download/")
        return io.BytesIO(shared_storage.objects[key])

    monkeypatch.setattr("worker.material_fetch._open_download", open_download)
    monkeypatch.setattr("worker.resource_fetch._open_download", open_download)
    bundle = tmp_path / "bundles" / claim["manifest"]["bundle_name"]
    collision_payloads = _collision_artifacts()
    artifacts = {
        hashlib.sha256(payload).hexdigest(): payload for payload in collision_payloads.values()
    }
    claim["manifest"]["input_artifacts"] = {
        name: f"sha256:{hashlib.sha256(payload).hexdigest()}"
        for name, payload in collision_payloads.items()
    }

    def run_worker(dirname: str):
        return execute_code(
            _WorkerClient(bundle, artifacts),
            claim,
            tmp_path / "worker-root" / dirname,
            {"node_key": "prepare"},
            threading.Semaphore(2),
            threading.Event(),
            1,
            threading.Event(),
            SimpleNamespace(proc_ref={}),
            ExecutionStatusReporter(None),
        )

    worker_v1_root = _dependency_root(
        job_db, original, tmp_path / "worker-root" / "materials_cache"
    )
    first = run_worker("first")
    assert first is not None and first.code_result is not None
    assert first.code_result["status"] == "completed", first.code_result["error_message"]
    _assert_result(tmp_path / "worker-root" / "first" / "job", "42", worker_v1_root)
    downloads_after_first = len(opened)
    assert downloads_after_first >= 3

    second = run_worker("cached")
    assert second is not None and second.code_result is not None
    assert second.code_result["status"] == "completed", second.code_result["error_message"]
    _assert_result(tmp_path / "worker-root" / "cached" / "job", "42", worker_v1_root)
    assert len(opened) == downloads_after_first
