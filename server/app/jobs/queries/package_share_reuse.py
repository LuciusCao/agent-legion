"""Pre-claim reused-material identity locks for package Shares."""

from __future__ import annotations

from typing import Any

from server.app.services.job_errors import ConflictError


def lock_reused_materials_tx(conn: Any, workspace_id: str, reuse: dict[str, str]) -> None:
    if not reuse:
        return
    requested = sorted((str(material_id), str(digest)) for digest, material_id in reuse.items())
    rows = conn.execute(
        """
        with requested(id, content_hash) as (
          select * from unnest(%s::text[], %s::text[])
        )
        select m.id, m.content_hash, m.status from materials m
        join requested r on r.id=m.id and r.content_hash=m.content_hash
        where m.workspace_id=%s
        order by m.id for key share of m
        """,
        (
            [material_id for material_id, _digest in requested],
            [digest for _material_id, digest in requested],
            workspace_id,
        ),
    ).fetchall()
    if len(rows) != len(requested) or any(row["status"] != "ready" for row in rows):
        raise ConflictError("Package share reused material is not ready or changed; retry")
