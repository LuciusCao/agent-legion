"""Exact execution identity, direct-output and authority evidence."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from scripts.stress.worker_resource_execution import (
    ContractViolationError,
)
from scripts.stress.worker_resource_execution import (
    ExecutionReadinessError as ExecutionReadinessError,
)
from scripts.stress.worker_resource_execution import (
    build_execution_expectations as build_execution_expectations,
)
from scripts.stress.worker_resource_execution import (
    require_done_executions as require_done_executions,
)
from scripts.stress.worker_resource_local_code import (
    host_code_direct_refs,
    partition_execution_expectations,
    read_host_code_leases,
    require_exclusive_execution_routes,
    require_host_code_leases,
)
from server.app.db.transaction import read_connection
from server.app.services.job_artifact_gzip import content_stream
from server.app.services.job_artifact_objects import artifact_storage_key
from server.app.services.job_artifact_remote import artifact_lease_staging_key, artifact_staging_key
from server.app.storage import ObjectStorage

_HASH = re.compile(r"^[0-9a-f]{64}$")


def require_restart_process_response(
    previous_status: Mapping[str, Any], pending: Mapping[str, Any], runtime: str
) -> tuple[int | None, float]:
    restarted = pending["status"]
    pid = restarted.get("pid")
    started = restarted.get("started_at")
    if not isinstance(started, (int, float)) or not isinstance(
        previous_status.get("started_at"), (int, float)
    ):
        raise ContractViolationError("restart response has no current executor process identity")
    if (
        pending.get("restarted") is not True
        or runtime not in (pending["config"].get("disabled_runtimes") or [])
        or not isinstance(restarted.get("worker_running"), bool)
        or restarted.get("registered") is not False
        or started <= previous_status["started_at"]
    ):
        raise ContractViolationError(f"{runtime} restart response was not a new pending process")
    if restarted.get("worker_running") is True:
        if not isinstance(pid, int) or pid <= 0 or pid == previous_status.get("pid"):
            raise ContractViolationError("restart response has no process identity")
    elif not restarted.get("failed") or restarted.get("exit_code") != 2:
        raise ContractViolationError("restart response was not a startup refusal")
    return pid, started


def require_direct_outputs(
    execution: Mapping[str, Any], expected_names: Iterable[str], workspace_id: str
) -> dict[str, dict[str, Any]]:
    """Require lease-bound staging refs with explicit legacy execution-key drain."""
    outcome_raw = execution.get("outcome_json")
    outcome = json.loads(outcome_raw) if isinstance(outcome_raw, str) else outcome_raw
    if not isinstance(outcome, Mapping):
        raise ContractViolationError(
            f"execution {execution.get('execution_id')} has no final outcome"
        )
    outputs = outcome.get("output_artifacts")
    expected = set(expected_names)
    if not expected or not isinstance(outputs, Mapping) or set(outputs) != expected:
        raise ContractViolationError(
            f"execution {execution.get('execution_id')} output set mismatch: "
            f"expected {sorted(expected)}, got {sorted(outputs) if isinstance(outputs, Mapping) else type(outputs).__name__}"
        )
    refs: dict[str, dict[str, Any]] = {}
    for name in sorted(expected):
        ref = outputs[name]
        if not isinstance(ref, Mapping):
            raise ContractViolationError(
                f"execution {execution['execution_id']} output {name} used legacy CAS or missing ref"
            )
        storage_key = ref.get("storage_key")
        size = ref.get("size_bytes")
        digest = ref.get("content_hash")
        job_id = execution["job_id"]
        legacy_key = artifact_staging_key(workspace_id, job_id, execution["execution_id"], name)
        if not (lease_id := execution.get("lease_id")):
            raise ContractViolationError(f"execution {execution['execution_id']} missing lease")
        lease_key = artifact_lease_staging_key(workspace_id, job_id, lease_id, name)
        expected_keys = {legacy_key, legacy_key + ".gz", lease_key, lease_key + ".gz"}
        if not isinstance(storage_key, str) or storage_key not in expected_keys:
            raise ContractViolationError(
                f"execution {execution['execution_id']} output {name} has wrong staging key"
            )
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ContractViolationError(
                f"execution {execution['execution_id']} output {name} has invalid size"
            )
        if not isinstance(digest, str) or not _HASH.fullmatch(digest):
            raise ContractViolationError(
                f"execution {execution['execution_id']} output {name} has invalid hash"
            )
        refs[name] = {
            "storage_key": storage_key,
            "size_bytes": size,
            "content_hash": digest,
        }
    return refs


def require_authority_key(
    workspace_id: str, job_id: str, name: str, key: Any, staging_key: str
) -> str:
    if not isinstance(key, str) or key.endswith(".gz") != staging_key.endswith(".gz"):
        raise ContractViolationError("staging/authority gzip form mismatch")
    legacy = artifact_storage_key(workspace_id, job_id, name)
    if key in {legacy, legacy + ".gz"}:
        return key
    prefix = f"jobs/{workspace_id}/{job_id}/.v/"
    if key.startswith(prefix):
        version, separator, artifact_name = key[len(prefix) :].partition("/")
        if separator and version not in {"", ".", ".."} and artifact_name in {name, name + ".gz"}:
            return key
    raise ContractViolationError(f"authority key is not for {workspace_id}/{job_id}/{name}")


def verify_authority_object(
    storage: ObjectStorage,
    *,
    execution_id: str,
    workspace_id: str,
    job_id: str,
    name: str,
    ref: Mapping[str, Any],
    row: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Cross-check direct ref, promoted manifest row, HEAD size and content digest."""
    if row is None:
        raise ContractViolationError(
            f"execution {execution_id} output {name} has no job_artifacts row"
        )
    authority_key = require_authority_key(
        workspace_id, job_id, name, row.get("storage_key"), str(ref["storage_key"])
    )
    if int(row.get("size_bytes", -1)) != int(ref["size_bytes"]):
        raise ContractViolationError(
            f"execution {execution_id} output {name} manifest size mismatch"
        )
    if row.get("content_hash") != ref["content_hash"]:
        raise ContractViolationError(
            f"execution {execution_id} output {name} manifest hash mismatch"
        )
    head = storage.head_object(authority_key)
    if head is None:
        raise ContractViolationError(
            f"execution {execution_id} output {name} authority object is missing"
        )
    if head.size_bytes != int(ref["size_bytes"]):
        raise ContractViolationError(f"execution {execution_id} output {name} object size mismatch")
    digest = hashlib.sha256()
    with content_stream(storage, authority_key) as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    if digest.hexdigest() != ref["content_hash"]:
        raise ContractViolationError(f"execution {execution_id} output {name} object hash mismatch")
    return {
        "execution_id": execution_id,
        "output": name,
        "direct_ref": dict(ref),
        "authority_key": authority_key,
        "object_verified": True,
    }


def verify_remote_uploads(
    *,
    dsn: str,
    storage: ObjectStorage,
    workspace_id: str,
    nodes: Mapping[str, Mapping[str, Any]],
    job_ids: list[str],
    worker_id: str,
    allow_host_code: bool = False,
) -> dict[str, Any]:
    """Wait-ready exact executions, then validate direct refs and authority bytes."""
    if not job_ids:
        raise ContractViolationError("measurement wave has no jobs")
    with read_connection(dsn) as conn:
        job_rows = conn.execute(
            "select id, workspace_id from jobs where id = any(%s)", (job_ids,)
        ).fetchall()
        job_node_rows = conn.execute(
            "select job_id, node_key from job_nodes where job_id = any(%s)", (job_ids,)
        ).fetchall()
        node_run_rows = conn.execute(
            "select id, job_id, node_key from node_runs where job_id = any(%s)",
            (job_ids,),
        ).fetchall()
        execution_rows = conn.execute(
            "select execution_id, lease_id, workspace_id, job_id, node_key, node_run_id,"
            " kind, worker_id, state, outcome_json from agent_execution_requests"
            " where job_id = any(%s)",
            (job_ids,),
        ).fetchall()
        lease_rows = read_host_code_leases(conn, job_ids, allow_host_code)
    expected = build_execution_expectations(
        job_ids=job_ids,
        workspace_id=workspace_id,
        nodes=nodes,
        job_rows=job_rows,
        job_node_rows=job_node_rows,
        node_run_rows=node_run_rows,
    )
    host_expected, remote_expected = partition_execution_expectations(expected, allow_host_code)
    done = require_done_executions(remote_expected, execution_rows, worker_id=worker_id)
    host_done = require_host_code_leases(host_expected, lease_rows)
    require_exclusive_execution_routes(
        remote_expected, host_expected, execution_rows, lease_rows, done, host_done
    )
    done.update(host_done)
    with read_connection(dsn) as conn:
        artifact_rows = conn.execute(
            "select job_id, node_key, name, storage_key, size_bytes, content_hash"
            " from job_artifacts where job_id = any(%s)",
            (job_ids,),
        ).fetchall()
    authority = {(row["job_id"], row["node_key"], row["name"]): row for row in artifact_rows}
    artifacts: list[dict[str, Any]] = []
    identities: list[dict[str, Any]] = []
    for key, execution in done.items():
        job_id, node_key, node_run_id = key
        expectation = expected[key]
        refs = (
            host_code_direct_refs(execution, expectation["outputs"], workspace_id, authority)
            if key in host_done
            else require_direct_outputs(execution, expectation["outputs"], workspace_id)
        )
        identities.append(
            {
                "workspace_id": workspace_id,
                "job_id": job_id,
                "node_key": node_key,
                "node_run_id": node_run_id,
                "kind": execution.get("kind", "code"),
                "execution_id": execution["execution_id"],
            }
        )
        for name, ref in refs.items():
            artifacts.append(
                verify_authority_object(
                    storage,
                    execution_id=execution["execution_id"],
                    workspace_id=workspace_id,
                    job_id=job_id,
                    name=name,
                    ref=ref,
                    row=authority.get((job_id, node_key, name)),
                )
            )
    return {
        "remote_execution_verified": bool(remote_expected),
        "direct_upload_verified": bool(remote_expected),
        "host_authority_verified": bool(host_expected),
        "execution_identities": identities,
        "artifacts": artifacts,
    }
