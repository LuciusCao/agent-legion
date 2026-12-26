"""Lease-bound artifact upload-spec refresh for the existing heartbeat."""

from __future__ import annotations

from typing import Any

from server.app.agent_broker.broker_result_commit import claimed_payload
from server.app.agent_broker.remote_artifact_support import build_artifact_uploads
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
    claimed = claimed_payload(broker, execution_id, worker_id)
    if claimed is None or str(claimed["lease_id"]) != lease_id:
        return None
    return build_artifact_uploads(
        object_store,
        claimed["manifest"],
        gzip_uploads=worker_protocol_version >= ARTIFACT_GZIP_PROTOCOL_VERSION,
    )
