from __future__ import annotations

from typing import Any


def rewind_v127(conn: Any) -> None:
    conn.execute("drop table if exists package_lifecycle_object_releases")
    conn.execute("drop table if exists package_lifecycle_operations")
    for table, trigger in (
        ("workspace_packages", "workspace_packages_source_tombstone"),
        ("release_package_items", "release_package_items_object_release"),
        ("package_share_items", "package_share_items_target_release"),
    ):
        conn.execute(f"drop trigger if exists {trigger} on {table}")
    for function in (
        "package_lifecycle_intent_immutable",
        "package_release_intent_immutable",
        "package_source_tombstone_monotonic",
        "package_object_release_monotonic",
    ):
        conn.execute(f"drop function if exists {function}()")
    for index in (
        "idx_release_package_items_live_storage_key",
        "idx_package_share_items_live_target_storage_key",
    ):
        conn.execute(f"drop index if exists {index}")
    conn.execute("alter table workspace_packages drop column if exists tombstoned_at")
    conn.execute("alter table workspace_packages drop column if exists tombstoned_by")
    conn.execute("alter table release_package_items drop column if exists object_released_at")
    conn.execute("alter table package_share_items drop column if exists target_released_at")
    conn.execute("alter table package_share_targets drop column if exists deleted_by")
    conn.execute("alter table package_share_targets drop column if exists deleted_at")
    conn.execute(
        "alter table package_share_targets drop constraint if exists package_share_targets_status_check"
    )
    conn.execute(
        "alter table package_share_targets add constraint package_share_targets_status_check"
        " check(status in ('active', 'revoked'))"
    )
    conn.execute("delete from schema_migrations where version >= 127")
