"""Material deletion probes across permanent and active derived-copy roots."""

from __future__ import annotations

from typing import Any

from server.app.db.dialect import ConnectSource
from server.app.jobs.queries.object_reference_roots import ObjectReferenceRoots
from server.app.services.job_errors import JobServiceError


class MaterialInUseError(JobServiceError):
    """Material is still referenced by a job input or active derived copy."""


def material_delete_blocked(connect_source: ConnectSource, conn: Any, row: Any) -> bool:
    material_id = str(row["id"])
    referenced = ObjectReferenceRoots(connect_source).existing_tx(
        conn, [str(row["storage_key"])], (material_id,)
    )
    return bool(referenced)


def material_delete_key(connect_source: ConnectSource, conn: Any, row: Any) -> str:
    if material_delete_blocked(connect_source, conn, row):
        raise MaterialInUseError("Material is referenced by an active derived copy")
    return str(row["storage_key"])
