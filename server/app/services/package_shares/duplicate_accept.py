"""Duplicate sync-run responses after transactional execution-input accept."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from server.app.jobs.queries.package_share_run_pins import (
    digest_with_execution_pins,
    package_share_freeze_from_run,
)
from server.app.services.run_item_resolution import create_run_response
from server.app.workflows.run_record import run_record


def duplicate_run_response(
    job_db: Any,
    *,
    workspace_id: str,
    workflow_key: str,
    source_kind: str,
    digest_payload: dict[str, Any],
    accepted: tuple[dict[str, Any], bool, str, bool] | None,
    declarations: Mapping[str, list[str]],
    item_count: int,
) -> dict[str, Any] | None:
    """Use pre-upsert status and resolved freeze, never heal-row presence, to respond.

    Failed duplicates heal with empty new-job ids whether counts were aligned or stale.
    Successful independent duplicates fall through to the legacy public error; actual
    Shared Resource or package freezes keep the resource idempotent response.
    """
    if accepted is not None:
        precreated, created, _pins_hash, was_failed = accepted
        if not created and (
            was_failed or declarations or package_share_freeze_from_run(precreated)["inputs"]
        ):
            healed = job_db.heal_failed_run_if_duplicate(
                workspace_id,
                workflow_key,
                source_kind,
                digest_with_execution_pins(digest_payload, precreated),
                align_created_count=True,
            )
            return create_run_response(run_record(healed or precreated), [], item_count)
        if created:
            job_db.delete_run_without_jobs(str(precreated["id"]))
            return None

    # #501: only a same-digest failed run is healed; a successful duplicate
    # keeps the public "No tasks were resolved" contract.
    healed = job_db.heal_failed_run_if_duplicate(
        workspace_id, workflow_key, source_kind, digest_payload
    )
    if healed is not None:
        return create_run_response(run_record(healed), [], item_count)
    return None
