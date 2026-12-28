from __future__ import annotations

import json
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from server.app.jobs import JobQueries
from server.app.services.node_memo import (
    attach_node_memo_audit,
    attach_remote_node_memo_audit,
    frozen_node_memo_config,
)
from server.app.services.node_memo_config import materialize_versioned_node_config
from server.app.services.vault import VaultService
from tests.executors.node_memo_store_helpers import (
    SCHEMA,
    MemoCase,
    _authority,
    _case,
    _entries,
    _execute,
    _finish,
    _result,
)

LEGACY_REVISION = "0f7b79f0-8a2c-4a0f-9e20-3c234e2ac14a"
READ_LANGUAGE = "def run(ctx):\n    ctx.artifacts.write_text('out.json', ctx.config['language'])\n"
READ_CONNECTION_CONFIG = (
    "def run(ctx):\n    ctx.artifacts.write_text('out.json', ctx.config['connection_config'])\n"
)
READ_VALUE_REPR = (
    "def run(ctx):\n    ctx.artifacts.write_text('out.json', repr(ctx.config['language']))\n"
)


def _local_snapshot(case: MemoCase) -> str:
    with case.job_db.read() as conn:
        row = conn.execute(
            "select config_snapshot_json from node_runs where job_id=%s", (case.job_id,)
        ).fetchone()
    return str(row["config_snapshot_json"])


def _remote_snapshot(case: MemoCase, manifest: dict | None = None) -> str:
    job = case.job_db.get_job(case.job_id)
    assert job is not None
    selected = {
        "workspace_id": case.workspace_id,
        "job_id": case.job_id,
        "node_key": case.node.key,
        "job_definition_snapshot_json": job["workflow_definition_snapshot_json"],
    }
    if manifest is None:
        manifest = {
            "config_schema": SCHEMA,
            "config": dict(case.effective_config),
            "secret_config": {},
        }
    with case.job_db.read() as conn:
        return attach_remote_node_memo_audit(conn, selected, manifest, "code", "{}")


def test_unknown_execution_config_keeps_execution_but_skips_local_remote_and_store(
    job_db: JobQueries, tmp_path: Path
) -> None:
    case = _case(job_db, tmp_path, config_overrides={"legacy_key": "execution-visible"})
    _authority(case)

    local_snapshot = _local_snapshot(case)
    remote_snapshot = _remote_snapshot(case)
    local_supported, local_reason, _ = frozen_node_memo_config(local_snapshot)
    remote_supported, remote_reason, _ = frozen_node_memo_config(remote_snapshot)

    assert not local_supported and local_reason == "unscoped_config"
    assert not remote_supported and remote_reason == "unscoped_config"
    assert "execution-visible" not in local_snapshot
    assert "execution-visible" not in remote_snapshot
    assert case.effective_config["legacy_key"] == "execution-visible"
    assert case.repo.finish(case.claimed.lease_id, _result(case)) is True
    assert _entries(case) == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [(float("inf"), b"inf"), (-float("inf"), b"-inf"), (float("nan"), b"nan")],
)
def test_nonfinite_config_executes_and_skips_local_remote_frozen_store(
    job_db: JobQueries, tmp_path: Path, value: float, expected: bytes
) -> None:
    case = _case(
        job_db,
        tmp_path,
        code=READ_VALUE_REPR,
        config_overrides={"language": value},
    )
    manifest = {
        "config_schema": SCHEMA,
        "config": dict(case.effective_config),
        "secret_config": {},
    }

    local_snapshot = _local_snapshot(case)
    remote_snapshot = _remote_snapshot(case, manifest)
    for snapshot in (local_snapshot, remote_snapshot):
        supported, reason, _ = frozen_node_memo_config(snapshot)
        assert not supported and reason == "non_canonical_config"
        assert "effective_config" not in json.loads(snapshot)["_node_memo"]
    prepared = manifest["_memo_execution_resolution"]
    materialized = materialize_versioned_node_config(prepared, case.job_db, {})
    assert repr(case.effective_config["language"]) == expected.decode()
    assert repr(materialized["language"]) == expected.decode()

    payload = _execute(case, tmp_path, READ_VALUE_REPR)
    assert payload == expected
    _finish(case, payload)
    assert _entries(case) == []


def test_unmarked_secret_ref_rotation_changes_local_remote_and_stored_fingerprints(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    workspace_id = "memo-store-unmarked-secret"
    config = {"language": {"secret_ref": "legacy-token"}}
    first = _case(
        job_db,
        tmp_path,
        workspace_id=workspace_id,
        config_overrides=config,
        vault_values={"legacy-token": "first-plaintext"},
    )
    first_local = _local_snapshot(first)
    first_remote = _remote_snapshot(first)
    _authority(first)
    assert first.repo.finish(first.claimed.lease_id, _result(first)) is True

    VaultService(job_db, {}).set(workspace_id, "legacy-token", "second-plaintext")
    second = _case(
        job_db,
        tmp_path,
        workspace_id=workspace_id,
        reuse_workspace=True,
        config_overrides=config,
    )
    second_local = _local_snapshot(second)
    second_remote = _remote_snapshot(second)
    _authority(second)
    assert second.repo.finish(second.claimed.lease_id, _result(second)) is True

    first_ok, _, first_document = frozen_node_memo_config(first_local)
    second_ok, _, second_document = frozen_node_memo_config(second_local)
    assert first_ok and second_ok
    assert first_document["config"]["language"]["revision"]
    assert (
        first_document["config"]["language"]["revision"]
        != second_document["config"]["language"]["revision"]
    )
    assert frozen_node_memo_config(first_remote) == (True, "", first_document)
    assert frozen_node_memo_config(second_remote) == (True, "", second_document)
    for snapshot, plaintext in (
        (first_local, "first-plaintext"),
        (first_remote, "first-plaintext"),
        (second_local, "second-plaintext"),
        (second_remote, "second-plaintext"),
    ):
        assert plaintext not in snapshot

    entries = _entries(first)
    assert len(entries) == 2
    assert len({entry["fingerprint_hash"] for entry in entries}) == 2
    assert len({entry["effective_config_hash"] for entry in entries}) == 2


def test_legacy_supported_audit_without_secret_revision_cannot_store_new_entry(
    job_db: JobQueries, tmp_path: Path
) -> None:
    case = _case(job_db, tmp_path)
    snapshot = json.loads(_local_snapshot(case))
    snapshot["_node_memo"]["effective_config"]["config"]["language"] = {
        "secret_ref": "legacy-token"
    }
    with case.job_db.write() as conn:
        conn.execute(
            "update node_runs set config_snapshot_json=%s where id=%s",
            (json.dumps(snapshot), case.claimed.node_run_id),
        )
    _authority(case)

    supported, reason, _ = frozen_node_memo_config(json.dumps(snapshot))
    assert not supported and reason == "secret_revision_missing"
    assert case.repo.finish(case.claimed.lease_id, _result(case)) is True
    assert _entries(case) == []


@pytest.mark.parametrize("revision", ["not-a-uuid", 17, LEGACY_REVISION.upper()])
def test_v2_invalid_revision_cannot_store_new_entry(
    job_db: JobQueries, tmp_path: Path, revision
) -> None:
    case = _case(job_db, tmp_path)
    snapshot = json.loads(_local_snapshot(case))
    snapshot["_node_memo"]["effective_config"]["config"]["language"] = {
        "secret_ref": "legacy-token",
        "revision": revision,
    }
    snapshot_json = json.dumps(snapshot)
    _replace_audit(case, snapshot_json)
    _authority(case)

    supported, reason, _ = frozen_node_memo_config(snapshot_json)
    assert not supported and reason == "secret_revision_invalid"
    assert case.repo.finish(case.claimed.lease_id, _result(case)) is True
    assert _entries(case) == []


def _replace_audit(case: MemoCase, snapshot_json: str) -> None:
    with case.job_db.write() as conn:
        conn.execute(
            "update node_runs set config_snapshot_json=%s where id=%s",
            (snapshot_json, case.claimed.node_run_id),
        )


def _legacy_snapshot(revision) -> str:
    return attach_node_memo_audit(
        "{}",
        {
            "version": 1,
            "supported": True,
            "reason": "",
            "effective_config": {
                "config": {"language": {"secret_ref": "legacy-token", "revision": revision}},
                "connection": None,
            },
        },
    )


def test_caller_connection_config_rotation_is_unsupported_and_never_stored(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    workspace_id = "memo-store-caller-connection"
    config = {"connection_config": {"secret_ref": "connection-config-token"}}
    first = _case(
        job_db,
        tmp_path,
        code=READ_CONNECTION_CONFIG,
        workspace_id=workspace_id,
        config_overrides=config,
        vault_values={"connection-config-token": "first-connection-plaintext"},
    )
    first_local = _local_snapshot(first)
    first_remote = _remote_snapshot(first)
    first.effective_config["connection_config"] = VaultService(job_db, {}).get(
        workspace_id, "connection-config-token"
    )
    first_payload = _execute(first, tmp_path, READ_CONNECTION_CONFIG)
    _finish(first, first_payload)

    second = _case(
        job_db,
        tmp_path,
        code=READ_CONNECTION_CONFIG,
        workspace_id=workspace_id,
        reuse_workspace=True,
        config_overrides=config,
        vault_values={"connection-config-token": "second-connection-plaintext"},
    )
    second_local = _local_snapshot(second)
    second_remote = _remote_snapshot(second)
    second.effective_config["connection_config"] = VaultService(job_db, {}).get(
        workspace_id, "connection-config-token"
    )
    second_payload = _execute(second, tmp_path, READ_CONNECTION_CONFIG)
    _finish(second, second_payload)

    assert first_payload == b"first-connection-plaintext"
    assert second_payload == b"second-connection-plaintext"
    for snapshot in (first_local, first_remote, second_local, second_remote):
        supported, reason, _ = frozen_node_memo_config(snapshot)
        assert not supported and reason == "unscoped_config"
        assert "connection-plaintext" not in snapshot
    assert _entries(first) == []


@pytest.mark.parametrize("revision", ["not-a-uuid", LEGACY_REVISION, 17])
def test_legacy_audit_revision_and_rotation_cannot_store_shared_fingerprint(
    job_db: JobQueries,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    revision,
) -> None:
    monkeypatch.setenv("AGENT_LEGION_VAULT_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("AGENT_LEGION_VAULT_MASTER_KEY_FILE", raising=False)
    workspace_id = f"memo-store-legacy-{str(revision).lower()}"
    config = {"language": {"secret_ref": "legacy-token"}}
    snapshots = []
    payloads = []

    def execute_and_finish(case: MemoCase, plaintext: str) -> None:
        snapshot = _legacy_snapshot(revision)
        snapshots.append(snapshot)
        _replace_audit(case, snapshot)
        case.effective_config["language"] = VaultService(job_db, {}).get(
            workspace_id, "legacy-token"
        )
        assert case.effective_config["language"] == plaintext
        payloads.append(_execute(case, tmp_path, READ_LANGUAGE))
        _finish(case, payloads[-1])

    first = _case(
        job_db,
        tmp_path,
        code=READ_LANGUAGE,
        workspace_id=workspace_id,
        config_overrides=config,
        vault_values={"legacy-token": "first-plaintext"},
    )
    execute_and_finish(first, "first-plaintext")
    second = _case(
        job_db,
        tmp_path,
        code=READ_LANGUAGE,
        workspace_id=workspace_id,
        reuse_workspace=True,
        config_overrides=config,
        vault_values={"legacy-token": "second-plaintext"},
    )
    execute_and_finish(second, "second-plaintext")

    assert payloads == [b"first-plaintext", b"second-plaintext"]
    assert _entries(first) == []
    for snapshot in snapshots:
        supported, reason, _ = frozen_node_memo_config(snapshot)
        assert not supported and reason == "audit_unsupported_version"
