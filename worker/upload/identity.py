"""Claim identity persisted in upload marker v2."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypedDict


class ClaimTaskIdentity(TypedDict):
    job_id: str
    workspace_id: str
    execution_generation: int


def claim_task_identity(claim: Mapping[str, Any]) -> ClaimTaskIdentity:
    return {
        "job_id": str(claim.get("job_id") or ""),
        "workspace_id": str(claim.get("workspace_id") or ""),
        "execution_generation": int(claim.get("execution_generation") or 0),
    }
