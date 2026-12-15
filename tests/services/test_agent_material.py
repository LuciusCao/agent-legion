"""Host dispatch/claim identity and admission for one Agent material."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from server.app.agent_broker.agent_claim_compatibility import live_claim_manifest
from server.app.agent_broker.agent_material import (
    agent_material_admission_reason,
    freeze_agent_material,
)
from server.app.agent_broker.artifact_object_block import inject_artifact_object_block
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.node_profile_pins import MANIFEST_KEY as NODE_PROFILE_PIN_MANIFEST_KEY
from server.app.workflows.agent_material import (
    MATERIAL_DOWNLOAD_KEY,
    MATERIAL_MANIFEST_KEY,
    MATERIAL_PATH_PLACEHOLDER,
)
from server.app.workflows.pi_protocol import build_platform_envelope
from server.app.workflows.schema import WorkflowNode, WorkflowNodeExecution
from server.app.workflows.velites_command import build_velites_command
from shared.material_cache import MaterializeError
from shared.protocol import AGENT_MATERIAL_PROTOCOL_VERSION
from tests.fakes.storage import FakeObjectStorage, etag_of

WORKSPACE_ID = "ws-agent-material"
MATERIAL_ID = "mat-agent-1"
PAYLOAD = b"agent-material-payload" * 20
HASH = hashlib.sha256(PAYLOAD).hexdigest()
STORAGE_KEY = f"{WORKSPACE_ID}/{HASH}/notes.txt"


def _node(*, runtime: str = "velites", material: bool = True) -> WorkflowNode:
    return WorkflowNode(
        key="review",
        label="Review",
        capability="",
        node_type="agent",
        material=material,
        execution=WorkflowNodeExecution(runtime=runtime, provider="stub", model="stub"),
    )


def _job(material_id: str = MATERIAL_ID) -> dict:
    return {
        "id": "job-agent-material",
        "input_json": json.dumps({"type": "material", "material_id": material_id}),
    }


@pytest.fixture
def material(job_db) -> str:
    with job_db.connect() as conn:
        conn.execute(
            "insert into workspaces(id, name) values (%s, 'AgentMaterial') on conflict(id) do nothing",
            (WORKSPACE_ID,),
        )
        conn.execute(
            "insert into materials(id, workspace_id, content_hash, filename, content_type,"
            " size_bytes, storage_key, status, created_by) values"
            " (%s, %s, %s, 'notes.txt', 'text/plain', %s, %s, 'ready', 'user-1')",
            (MATERIAL_ID, WORKSPACE_ID, HASH, len(PAYLOAD), STORAGE_KEY),
        )
    return MATERIAL_ID


def _storage() -> FakeObjectStorage:
    return FakeObjectStorage(objects={STORAGE_KEY: PAYLOAD})


def _freeze(
    job_db,
    tmp_path: Path,
    storage: FakeObjectStorage,
    manifest: dict | None = None,
    job: dict | None = None,
):
    target = manifest if manifest is not None else {}
    block = freeze_agent_material(
        target,
        node=_node(),
        runtime="velites",
        workspace_id=WORKSPACE_ID,
        job=job or _job(),
        connect_source=job_db.dsn_identity,
        cache_root=tmp_path,
        storage=storage,
    )
    return target, block


def test_host_freezes_identity_and_reuses_cache_but_never_persists_path_or_bytes(
    job_db, material, tmp_path: Path
) -> None:
    storage = _storage()
    manifest, block = _freeze(job_db, tmp_path, storage)
    assert block is not None and Path(block["path"]).read_bytes() == PAYLOAD
    declared = manifest[MATERIAL_MANIFEST_KEY]
    assert declared == {
        "version": 1,
        "material_id": MATERIAL_ID,
        "filename": "notes.txt",
        "content_type": "text/plain",
        "size_bytes": len(PAYLOAD),
        "content_hash": HASH,
        "upload_generation": 0,
        "sha256": HASH,
    }
    assert storage.opened == 1
    assert "path" not in declared and "download_url" not in declared
    assert PAYLOAD.decode() not in json.dumps(manifest)

    repeated, _ = _freeze(job_db, tmp_path, storage)
    assert repeated[MATERIAL_MANIFEST_KEY] == declared, "rerun keeps the frozen material identity"
    assert storage.opened == 1, "the second Host dispatch must hit the content-addressed cache"


def test_host_cache_poison_and_wrong_input_fail_closed(job_db, material, tmp_path: Path) -> None:
    storage = _storage()
    manifest, block = _freeze(job_db, tmp_path, storage)
    assert block is not None
    Path(block["path"]).write_bytes(b"x" * len(PAYLOAD))
    with pytest.raises(ValueError, match="cache sha256"):
        _freeze(job_db, tmp_path, storage)

    with pytest.raises(ValueError, match="ordinary material"):
        freeze_agent_material(
            {},
            node=_node(),
            runtime="velites",
            workspace_id=WORKSPACE_ID,
            job={"input_json": {"type": "ref", "external_id": "x"}},
            connect_source=job_db.dsn_identity,
            cache_root=tmp_path,
            storage=storage,
        )
    with pytest.raises(ValueError, match="requires the velites runtime"):
        freeze_agent_material(
            {},
            node=_node(runtime="pi"),
            runtime="pi",
            workspace_id=WORKSPACE_ID,
            job=_job(),
            connect_source=job_db.dsn_identity,
            cache_root=tmp_path,
            storage=storage,
        )


def test_hashless_material_freezes_actual_sha256(job_db, tmp_path: Path) -> None:
    payload = b"legacy-hashless-agent"
    key = f"{WORKSPACE_ID}/legacy/v2g0/file.bin"
    storage = FakeObjectStorage(objects={key: payload})
    with job_db.connect() as conn:
        conn.execute(
            "insert into workspaces(id, name) values (%s, 'AgentMaterial') on conflict(id) do nothing",
            (WORKSPACE_ID,),
        )
        conn.execute(
            "insert into materials(id, workspace_id, content_hash, filename, content_type,"
            " size_bytes, storage_key, status, created_by, object_etag) values"
            " ('mat-legacy', %s, '', 'file.bin', 'application/octet-stream', %s, %s,"
            " 'ready', 'user-1', %s)",
            (WORKSPACE_ID, len(payload), key, etag_of(payload)),
        )
    manifest = {}
    freeze_agent_material(
        manifest,
        node=_node(),
        runtime="velites",
        workspace_id=WORKSPACE_ID,
        job=_job("mat-legacy"),
        connect_source=job_db.dsn_identity,
        cache_root=tmp_path,
        storage=storage,
    )
    declared = manifest[MATERIAL_MANIFEST_KEY]
    assert declared["content_hash"] == ""
    assert declared["sha256"] == hashlib.sha256(payload).hexdigest()
    assert storage.opened == 1

    _freeze(job_db, tmp_path, storage, job=_job("mat-legacy"))
    assert storage.opened == 1, "a verified hashless marker also avoids repeat downloads"
    cached_path = tmp_path / "ma" / "mat-legacy-v2g0"
    cached_path.write_bytes(b"x" * len(payload))
    with pytest.raises(ValueError, match="cache sha256"):
        _freeze(job_db, tmp_path, storage, job=_job("mat-legacy"))
    assert storage.opened == 1, "an existing marker must fail closed, not self-heal silently"

    marker = cached_path.with_name(f".{cached_path.name}.material-sha256")
    marker.unlink()
    with pytest.raises(ValueError, match="cache sha256"):
        _freeze(job_db, tmp_path, storage, job=_job("mat-legacy"))
    assert storage.opened == 2, "a missing legacy marker requires an ETag-verified origin read"


def test_claim_revalidates_identity_and_old_workers_stay_queued(
    job_db, material, tmp_path: Path
) -> None:
    storage = _storage()
    manifest, _ = _freeze(job_db, tmp_path, storage)
    manifest.update(
        {
            "execution_id": "exec-material-1",
            "workspace_id": WORKSPACE_ID,
            "job_id": "job-agent-material",
            "input_artifacts": {},
            "expected_outputs": [],
            "execution": {"timeout_seconds": 60},
        }
    )
    objects = JobArtifactObjectStore(job_db.dsn_identity, storage)
    assert agent_material_admission_reason(manifest, AGENT_MATERIAL_PROTOCOL_VERSION - 1) == (
        "agent_material_protocol_too_old"
    )
    assert agent_material_admission_reason(manifest, AGENT_MATERIAL_PROTOCOL_VERSION) is None
    with pytest.raises(MaterializeError, match="protocol v9"):
        inject_artifact_object_block(
            objects, manifest, worker_protocol_version=AGENT_MATERIAL_PROTOCOL_VERSION - 1
        )

    inject_artifact_object_block(
        objects, manifest, worker_protocol_version=AGENT_MATERIAL_PROTOCOL_VERSION
    )
    descriptor = manifest[MATERIAL_DOWNLOAD_KEY]
    assert descriptor["download_url"].startswith("https://s3.test/download/")
    assert descriptor["content_hash"] == HASH
    assert descriptor["size_bytes"] == len(PAYLOAD)
    assert "storage_key" not in descriptor
    assert "path" not in descriptor

    with job_db.connect() as conn:
        conn.execute("update materials set upload_generation=1 where id=%s", (MATERIAL_ID,))
    with pytest.raises(MaterializeError, match="identity changed.*upload_generation"):
        inject_artifact_object_block(
            objects, manifest, worker_protocol_version=AGENT_MATERIAL_PROTOCOL_VERSION
        )
    with job_db.connect() as conn:
        conn.execute("update materials set upload_generation=0 where id=%s", (MATERIAL_ID,))
        conn.execute("delete from materials where id=%s", (MATERIAL_ID,))
    with pytest.raises(MaterializeError, match="material not found"):
        inject_artifact_object_block(
            objects, manifest, worker_protocol_version=AGENT_MATERIAL_PROTOCOL_VERSION
        )


def test_velites_command_and_prompt_carry_metadata_only() -> None:
    declared = {
        "version": 1,
        "material_id": MATERIAL_ID,
        "filename": "notes.txt",
        "content_type": "text/plain",
        "size_bytes": len(PAYLOAD),
        "content_hash": HASH,
        "upload_generation": 0,
        "sha256": HASH,
    }
    manifest = {
        "job_id": "job-1",
        "node_key": "review",
        "inputs": ["upstream.json"],
        "expected_outputs": ["answer.json"],
        "execution": {"binary": "velites"},
        "tools": ["read"],
        MATERIAL_MANIFEST_KEY: declared,
    }
    command = build_velites_command(
        manifest,
        skill_dir=Path("{skill_dir}"),
        session_dir=Path("{session_dir}"),
        session_name="session",
        prompt_file=Path("{prompt_file}"),
        prompt_instruction="run",
    )
    assert command[command.index("--material") + 1] == MATERIAL_PATH_PLACEHOLDER
    assert command[command.index("--material-sha256") + 1] == HASH
    assert command[command.index("--material-size-bytes") + 1] == str(len(PAYLOAD))
    prompt = build_platform_envelope(
        manifest, job_dir=Path("{job_dir}"), skill_dir=Path("{skill_dir}")
    )
    assert f"sha256: {HASH}" in prompt
    assert f"path: {MATERIAL_PATH_PLACEHOLDER}" in prompt
    assert "upstream.json" in prompt
    assert PAYLOAD.decode() not in prompt
    assert "Read this file with the read or bash tool; no other cache entry is readable." in prompt

    visual_manifest = {**manifest, "tools": ["read", "read_media"]}
    visual_prompt = build_platform_envelope(
        visual_manifest, job_dir=Path("{job_dir}"), skill_dir=Path("{skill_dir}")
    )
    assert (
        "For PNG/JPEG visual inspection, you must use read_media with the exact declared "
        "material path above." in visual_prompt
    )
    assert (
        "For other content, use read or bash when enabled; no other cache entry is readable."
        in visual_prompt
    )
    assert "Read this file with the read or bash tool" not in visual_prompt

    del manifest[MATERIAL_MANIFEST_KEY]
    legacy = build_platform_envelope(
        manifest, job_dir=Path("{job_dir}"), skill_dir=Path("{skill_dir}")
    )
    assert "Declared material input" not in legacy
    assert (
        "outside the working directory and the skill directory. "
        "Finish after all required outputs" in legacy
    )


def test_replay_and_upgrade_claim_rerender_keep_material_identity() -> None:
    declared = {
        "version": 1,
        "material_id": MATERIAL_ID,
        "filename": "notes.txt",
        "content_type": "text/plain",
        "size_bytes": len(PAYLOAD),
        "content_hash": HASH,
        "upload_generation": 0,
        "sha256": HASH,
    }
    manifest = {
        "execution_id": "exec-replay",
        "workspace_id": WORKSPACE_ID,
        "job_id": "job-replay",
        "node_key": "review",
        "agent_id": "review",
        "runtime": "velites",
        "capability": "review",
        "inputs": [],
        "expected_outputs": [],
        "tools": ["read"],
        "config": {},
        "additional_prompt": "frozen prompt",
        "prompt_mode": "append",
        "execution": {
            "binary": "velites",
            "provider": "stub",
            "model": "stub",
            "timeout_seconds": 1800,
            "no_sandbox": False,
            "sandbox_network": False,
        },
        MATERIAL_MANIFEST_KEY: declared,
    }
    row = {
        "manifest_json": json.dumps(manifest),
        "revision_definition_json": json.dumps(
            {
                "nodes": {
                    "review": {
                        "label": "Upgraded review",
                        "execution": {"runtime": "velites", "provider": "stub", "model": "stub"},
                    }
                }
            }
        ),
        "node_key": "review",
        "runtime": "velites",
        "workspace_timeout_override": None,
    }
    upgraded = live_claim_manifest(row)
    assert upgraded[MATERIAL_MANIFEST_KEY] == declared
    assert upgraded["node_label"] == "Upgraded review"
    assert "--material" in upgraded["command_spec"]["command"]

    replay_manifest = dict(manifest)
    replay_manifest[NODE_PROFILE_PIN_MANIFEST_KEY] = {"execution": {"runtime": "velites"}}
    row["manifest_json"] = json.dumps(replay_manifest)
    row["revision_definition_json"] = json.dumps(
        {"nodes": {"review": {"execution": {"provider": "other", "model": "other"}}}}
    )
    replayed = live_claim_manifest(row)
    assert replayed[MATERIAL_MANIFEST_KEY] == declared
    assert replayed["execution"]["provider"] == "stub", "replay keeps its frozen profile"
    assert replayed["additional_prompt"] == "frozen prompt"
