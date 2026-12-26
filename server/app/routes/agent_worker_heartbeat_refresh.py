"""Optional artifact-spec refresh arm of the single Worker heartbeat."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from server.app.agent_broker.remote_artifact_refresh import refresh_artifact_uploads
from server.app.routes.agent_workers_contracts import AgentHeartbeatRequest
from shared.protocol import ARTIFACT_UPLOAD_REFRESH_PROTOCOL_VERSION


def refreshed_uploads(
    broker: Any,
    object_store: Any,
    *,
    execution_id: str,
    worker: dict[str, Any],
    lease_id: str,
    payload: AgentHeartbeatRequest | None,
) -> dict[str, dict[str, str]] | None:
    protocol = int(worker["protocol_version"])
    if (
        protocol < ARTIFACT_UPLOAD_REFRESH_PROTOCOL_VERSION
        or payload is None
        or not payload.artifact_uploads
    ):
        return None
    try:
        refreshed = refresh_artifact_uploads(
            broker,
            object_store,
            execution_id=execution_id,
            worker_id=str(worker["worker_id"]),
            lease_id=lease_id,
            worker_protocol_version=protocol,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if refreshed is None:
        raise HTTPException(status_code=409, detail="execution lease changed during refresh")
    return refreshed
