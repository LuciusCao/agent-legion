"""Package-owned permanent roots with explicit lifecycle release markers."""

from __future__ import annotations

from typing import Any


def probe_release_package_target(conn: Any, keys: list[str], _: tuple[str, ...]) -> set[str]:
    rows = conn.execute(
        "select storage_key from release_package_items"
        " where storage_key=any(%s) and object_released_at is null",
        (keys,),
    ).fetchall()
    return {str(row["storage_key"]) for row in rows}


def probe_package_share_target(
    conn: Any, keys: list[str], ignored_material_ids: tuple[str, ...]
) -> set[str]:
    rows = conn.execute(
        "select target_storage_key as storage_key from package_share_items"
        " where target_storage_key=any(%s) and target_released_at is null"
        " and status in ('ready', 'reused') and not (target_material_id=any(%s))",
        (keys, list(ignored_material_ids)),
    ).fetchall()
    return {str(row["storage_key"]) for row in rows}
