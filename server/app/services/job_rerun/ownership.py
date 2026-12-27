"""Read-only rerun ownership predicate shared by single and batch planning."""

from __future__ import annotations

from typing import Any

from server.app.agent_broker.reporting_spool import ReportingLeaseState
from server.app.services.job_operation_error import JobOperationError


def rerun_ownership_error(
    job_id: str,
    actual_node_key: str,
    affected: set[str],
    nodes: list[dict[str, Any]],
    lease_states: list[ReportingLeaseState],
    current_generation: int | None = None,
) -> JobOperationError | None:
    for state in lease_states:
        if (
            state.reporting_active
            and (state.node_key in affected or state.request_node_key in affected)
            and not state.reporting_owned
        ):
            return JobOperationError(
                job_id,
                "rerun",
                "skipped",
                actual_node_key,
                "busy",
                "Active reporting spool lease identity drift inside rerun spool scope",
            )
        revocable = state.reporting_owned and state.node_key in affected
        if state.unexpired and not revocable:
            message = (
                "Node has an active executor lease"
                if state.node_key == actual_node_key
                else "Job has an active executor lease outside rerun spool scope"
            )
            return JobOperationError(job_id, "rerun", "skipped", actual_node_key, "busy", message)
    reporting_rows = {
        (state.node_key, state.execution_generation)
        for state in lease_states
        if state.reporting_owned and state.node_key in affected
    }
    if any(
        node["status"] == "running"
        and (
            str(node["node_key"]),
            int(node.get("execution_generation", current_generation) or 0),
        )
        not in reporting_rows
        for node in nodes
    ):
        return JobOperationError(
            job_id,
            "rerun",
            "skipped",
            actual_node_key,
            "busy",
            "Job has running nodes outside rerun spool scope",
        )
    return None
