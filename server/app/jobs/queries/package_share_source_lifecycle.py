"""Source-package lock boundary for package-dependent run acceptance."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


def lock_accept_source_packages_tx(conn: Any, rows: Iterable[Mapping[str, Any]]) -> None:
    identities = sorted(
        {
            (str(row["source_workspace_id"]), int(row["source_package_id"]))
            for row in rows
            if row.get("source_package_row_id") is not None
        }
    )
    if not identities:
        return
    conn.execute(
        """
        with requested(workspace_id, package_id) as (
          select * from unnest(%s::text[], %s::bigint[])
        )
        select p.id from workspace_packages p
        join requested r on r.workspace_id=p.workspace_id and r.package_id=p.id
        order by p.workspace_id, p.id for key share of p
        """,
        tuple(list(column) for column in zip(*identities, strict=True)),
    ).fetchall()


def candidate_package_share_rows_tx(
    conn: Any, workspace_id: str, inputs: list[dict[str, str]]
) -> list[dict[str, Any]]:
    if not inputs:
        return []
    rows = conn.execute(
        """
        with requested(type, id) as (
          select * from unnest(%s::text[], %s::text[])
        )
        select distinct r.type, r.id, s.id as share_id, s.target_id,
          s.target_generation, t.status as target_status, t.generation as current_generation,
          s.source_workspace_id, s.source_package_id, p.id as source_package_row_id,
          p.tombstoned_at as source_tombstoned_at
        from requested r
        join package_share_items i on (
          (r.type='material' and i.target_material_id=r.id)
          or (r.type='bundle' and i.target_bundle_id=r.id)
        )
        join package_shares s on s.id=i.share_id and s.generation=i.generation
          and s.target_workspace_id=%s and s.status='ready'
          and i.status in ('ready', 'reused')
        join package_share_targets t on t.id=s.target_id
        left join workspace_packages p on p.workspace_id=s.source_workspace_id
          and p.id=s.source_package_id
        order by r.type, r.id, s.id
        """,
        (
            [item["type"] for item in inputs],
            [item["id"] for item in inputs],
            workspace_id,
        ),
    ).fetchall()
    return [dict(row) for row in rows]
