"""Heartbeat route for the Agent Worker data plane.

Split from ``agent_worker_claims`` for the file-size budget (mirrors the
original ``agent_workers.py`` → claims split): the claim factory mounts this
registration on the shared router. The per-Worker batch heartbeat (protocol
v5, #352) lives in ``agent_worker_heartbeat_batch``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response

from server.app.agent_broker import AgentExecutionBroker
from server.app.agent_control.registry import CODE_PROTOCOL_VERSION
from server.app.routes.agent_worker_heartbeat_batch import register_batch_heartbeat_route
from server.app.routes.agent_worker_heartbeat_refresh import refreshed_uploads
from server.app.routes.agent_workers_contracts import AgentHeartbeatRequest, AgentHeartbeatResponse


def register_heartbeat_route(
    router: APIRouter,
    broker: AgentExecutionBroker,
    authorize_worker: Callable[..., dict[str, Any]],
    require_lease_id: Callable[[Request], str],
    job_artifact_objects: Any = None,
) -> None:
    @router.post(
        "/agent-executions/{execution_id}/heartbeat",
        response_model=AgentHeartbeatResponse,
        response_model_exclude_none=True,
    )
    def heartbeat(
        execution_id: str, request: Request, payload: AgentHeartbeatRequest | None = None
    ) -> Response | AgentHeartbeatResponse:
        worker = authorize_worker(request)
        worker_id = str(worker["worker_id"])
        lease_id = require_lease_id(request)
        if not broker.heartbeat(execution_id, worker_id, lease_id):
            raise HTTPException(status_code=409, detail="execution is not owned by this Worker")
        protocol = int(worker["protocol_version"])
        uploads = refreshed_uploads(
            broker,
            job_artifact_objects,
            execution_id=execution_id,
            worker=worker,
            lease_id=lease_id,
            payload=payload,
        )
        if protocol >= CODE_PROTOCOL_VERSION:
            cancelled = broker.cancelled_code_executions(worker_id)
            return AgentHeartbeatResponse(
                cancelled_execution_ids=cancelled, artifact_uploads=uploads
            )
        return Response(status_code=204)

    register_batch_heartbeat_route(router, broker, authorize_worker)
