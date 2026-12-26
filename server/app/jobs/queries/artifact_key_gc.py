"""Compatibility wrappers for registered object-reference root probes."""

from __future__ import annotations

from typing import Any

from server.app.jobs.queries.object_reference_roots import probe_object_reference_roots


def load_all_object_storage_keys(conn: Any) -> set[str]:
    rows = conn.execute(
        "select storage_key from job_artifacts union select storage_key from materials"
        " union select storage_key from shared_resource_files"
        " union select storage_key from release_package_items"
    )
    return {str(row["storage_key"]) for row in rows}


def load_existing_object_storage_keys(
    conn: Any, storage_keys: list[str], ignored_material_ids: tuple[str, ...] = ()
) -> set[str]:
    return probe_object_reference_roots(conn, storage_keys, ignored_material_ids)
