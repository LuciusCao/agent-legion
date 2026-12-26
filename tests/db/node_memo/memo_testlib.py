from __future__ import annotations

import hashlib
from typing import Any

WS = "memo-ws"
OTHER_WS = "memo-other"
JOB_ID = "memo-job"
NODE_KEY = "memo-node"


def seed_source(
    conn: Any,
    *,
    workspace_id: str = WS,
    job_id: str = JOB_ID,
    node_key: str = NODE_KEY,
    generation: int = 0,
    names: tuple[str, ...] = ("out.json",),
) -> tuple[int, list[dict[str, Any]]]:
    conn.execute(
        "insert into workspaces(id, name) values (%s, %s) on conflict(id) do nothing",
        (workspace_id, workspace_id),
    )
    conn.execute(
        "insert into jobs(id, workspace_id, source_type, source_id, execution_generation)"
        " values (%s, %s, 'test', %s, %s)",
        (job_id, workspace_id, job_id, generation),
    )
    run_id = int(
        conn.execute(
            "insert into node_runs(job_id, node_key, status, execution_generation)"
            " values (%s, %s, 'completed', %s) returning id",
            (job_id, node_key, generation),
        ).fetchone()["id"]
    )
    objects: list[dict[str, Any]] = []
    for name in names:
        payload = f"{workspace_id}/{job_id}/{name}".encode()
        version = hashlib.sha256(f"version:{job_id}:{name}".encode()).hexdigest()[:32]
        objects.append(
            {
                "name": name,
                "storage_key": f"jobs/{workspace_id}/{job_id}/.v/{version}/{name}",
                "size_bytes": len(payload),
                "content_hash": hashlib.sha256(payload).hexdigest(),
            }
        )
        conn.execute(
            "insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes,"
            " content_hash) values (%s, %s, %s, %s, %s, %s)",
            (
                job_id,
                node_key,
                name,
                objects[-1]["storage_key"],
                objects[-1]["size_bytes"],
                objects[-1]["content_hash"],
            ),
        )
    return run_id, objects


def entry_kwargs(
    run_id: int,
    objects: list[dict[str, Any]],
    *,
    workspace_id: str = WS,
    job_id: str = JOB_ID,
    node_key: str = NODE_KEY,
    generation: int = 0,
    fingerprint_hash: str | None = None,
) -> dict[str, Any]:
    return {
        "workspace_id": workspace_id,
        "node_key": node_key,
        "fingerprint_version": 1,
        "fingerprint_hash": fingerprint_hash or hashlib.sha256(b"fingerprint").hexdigest(),
        "code_hash": hashlib.sha256(b"code").hexdigest(),
        "input_hash": hashlib.sha256(b"inputs").hexdigest(),
        "effective_config_hash": hashlib.sha256(b"effective-config").hexdigest(),
        "source_job_id": job_id,
        "source_node_run_id": run_id,
        "source_execution_generation": generation,
        "objects": objects,
    }
