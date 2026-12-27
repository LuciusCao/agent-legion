"""Lease-bound artifact upload-spec refresh for the existing heartbeat."""

from __future__ import annotations

import json
from typing import Any

from server.app.agent_broker.remote_artifact_support import build_artifact_uploads
from server.app.db.transaction import read_connection
from shared.protocol import ARTIFACT_GZIP_PROTOCOL_VERSION


def refresh_artifact_uploads(
    broker: Any,
    object_store: Any,
    *,
    execution_id: str,
    worker_id: str,
    lease_id: str,
    worker_protocol_version: int,
) -> dict[str, dict[str, str]] | None:
    if object_store is None or not object_store.enabled:
        raise ValueError("artifact upload refresh requires object storage")
    with read_connection(broker.database_dsn) as conn:
        claimed = conn.execute(
            "select r.manifest_json, r.lease_id, r.execution_generation as request_generation,"
            " l.execution_generation as lease_generation, j.execution_generation as job_generation"
            " from agent_execution_requests r"
            " join jobs j on j.id=r.job_id"
            " join executor_leases l on l.id=r.lease_id and l.status='active'"
            " and l.execution_id=r.execution_id and l.job_id=r.job_id and l.node_key=r.node_key"
            " and l.node_run_id=r.node_run_id"
            " where r.execution_id=%s and r.worker_id=%s"
            " and r.state in ('claimed', 'reporting')",
            (execution_id, worker_id),
        ).fetchone()
    if (
        claimed is None
        or str(claimed["lease_id"]) != lease_id
        or len(
            {
                int(claimed[key])
                for key in ("request_generation", "lease_generation", "job_generation")
            }
        )
        != 1
    ):
        return None
    return build_artifact_uploads(
        object_store,
        json.loads(claimed["manifest_json"]),
        lease_id=lease_id,
        gzip_uploads=worker_protocol_version >= ARTIFACT_GZIP_PROTOCOL_VERSION,
    )
