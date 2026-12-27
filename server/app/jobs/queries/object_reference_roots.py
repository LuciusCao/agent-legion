"""Registered object-storage reference roots and bounded candidate probes.

State matrix for temporary roots:

- release source: package ``queued|building`` AND item ``pending``;
- shared-resource source: version ``copying``;
- package-share source: share ``copying`` AND item generation is current;
- current remote/local lease staging: lease ``active`` (including an expired row
  awaiting the sweeper);
- legacy execution-key remote staging: request ``queued|claimed|reporting`` until
  the rolling-upgrade result drain closes.

Every other state releases the temporary reference. Owned target rows, all
material rows (including failed/expired rows), unreleased package item targets,
and memo refs whose entry is ``active`` and ``released_at IS NULL`` are permanent
roots until their own lifecycle removes or releases them. Probes are the single registry used by scans and
fresh revalidation; adding a root requires its index, state-matrix and deletion
family tests in the same change.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal

from server.app.db.dialect import ConnectSource
from server.app.db.transaction import read_connection
from server.app.jobs.queries.node_memo import probe_node_memo_object_refs
from server.app.jobs.queries.object_reference_package_roots import (
    probe_package_share_target,
    probe_release_package_target,
)

RootProbe = Callable[[Any, list[str], tuple[str, ...]], set[str]]


@dataclass(frozen=True)
class ObjectReferenceRoot:
    name: str
    lifetime: Literal["permanent", "temporary"]
    probe: RootProbe

    def probe_tx(
        self,
        conn: Any,
        storage_keys: list[str],
        ignored_material_ids: tuple[str, ...] = (),
    ) -> set[str]:
        return self.probe(conn, storage_keys, ignored_material_ids)


def _row_keys(rows: Iterable[Any]) -> set[str]:
    return {str(row["storage_key"]) for row in rows}


def _permanent_column_root(table: str) -> RootProbe:
    def probe(conn: Any, keys: list[str], ignored_material_ids: tuple[str, ...]) -> set[str]:
        if table == "materials":
            rows = conn.execute(
                "select storage_key from materials where storage_key=any(%s) and not (id=any(%s))",
                (keys, list(ignored_material_ids)),
            ).fetchall()
        else:
            rows = conn.execute(
                f"select storage_key from {table} where storage_key=any(%s)", (keys,)
            ).fetchall()
        return _row_keys(rows)

    return probe


def _release_pending_source(conn: Any, keys: list[str], _: tuple[str, ...]) -> set[str]:
    rows = conn.execute(
        "select i.source_storage_key as storage_key from release_package_items i"
        " join workspace_packages p on p.id=i.package_id"
        " where i.source_storage_key=any(%s) and i.status='pending'"
        " and p.status in ('queued', 'building')",
        (keys,),
    ).fetchall()
    return _row_keys(rows)


def _shared_copying_source(conn: Any, keys: list[str], _: tuple[str, ...]) -> set[str]:
    rows = conn.execute(
        "select f.source_storage_key as storage_key from shared_resource_files f"
        " join shared_resource_versions v on v.id=f.version_id"
        " where f.source_storage_key=any(%s) and v.status='copying'",
        (keys,),
    ).fetchall()
    return _row_keys(rows)


def _package_share_copying_source(conn: Any, keys: list[str], _: tuple[str, ...]) -> set[str]:
    rows = conn.execute(
        "select i.source_storage_key as storage_key from package_share_items i"
        " join package_shares s on s.id=i.share_id"
        " where i.source_storage_key=any(%s) and s.status='copying'"
        " and i.generation=s.generation",
        (keys,),
    ).fetchall()
    return _row_keys(rows)


def _staging_candidates(keys: list[str]) -> dict[str, list[tuple[str, str, str]]]:
    candidates: dict[str, list[tuple[str, str, str]]] = {}
    for key in keys:
        parts = key.split("/")
        if len(parts) < 5 or parts[0] != "jobs-staging" or not all(parts[:4]):
            continue
        candidates.setdefault(parts[3], []).append((parts[1], parts[2], key))
    return candidates


def _request_active_staging(conn: Any, keys: list[str], _: tuple[str, ...]) -> set[str]:
    candidates = _staging_candidates(keys)
    if not candidates:
        return set()
    rows = conn.execute(
        "select execution_id, workspace_id, job_id from agent_execution_requests"
        " where execution_id=any(%s) and state in ('queued', 'claimed', 'reporting')",
        (list(candidates),),
    ).fetchall()
    return _matching_staging_keys(rows, "execution_id", candidates)


def _lease_active_staging(conn: Any, keys: list[str], _: tuple[str, ...]) -> set[str]:
    candidates = _staging_candidates(keys)
    if not candidates:
        return set()
    rows = conn.execute(
        "select id, workspace_id, job_id from executor_leases where id=any(%s) and status='active'",
        (list(candidates),),
    ).fetchall()
    return _matching_staging_keys(rows, "id", candidates)


def _matching_staging_keys(
    rows: Iterable[Any], identity_column: str, candidates: dict[str, list[tuple[str, str, str]]]
) -> set[str]:
    found: set[str] = set()
    for row in rows:
        for workspace_id, job_id, key in candidates.get(str(row[identity_column]), ()):
            if workspace_id == str(row["workspace_id"]) and job_id == str(row["job_id"]):
                found.add(key)
    return found


OBJECT_REFERENCE_ROOTS: tuple[ObjectReferenceRoot, ...] = (
    ObjectReferenceRoot(
        "job_artifacts.storage_key", "permanent", _permanent_column_root("job_artifacts")
    ),
    ObjectReferenceRoot("materials.storage_key", "permanent", _permanent_column_root("materials")),
    ObjectReferenceRoot(
        "release_package_items.storage_key", "permanent", probe_release_package_target
    ),
    ObjectReferenceRoot(
        "package_share_items.target_storage_key", "permanent", probe_package_share_target
    ),
    ObjectReferenceRoot(
        "shared_resource_files.storage_key",
        "permanent",
        _permanent_column_root("shared_resource_files"),
    ),
    ObjectReferenceRoot(
        "release_package_items.pending_source_storage_key",
        "temporary",
        _release_pending_source,
    ),
    ObjectReferenceRoot(
        "shared_resource_files.copying_source_storage_key",
        "temporary",
        _shared_copying_source,
    ),
    ObjectReferenceRoot(
        "package_share_items.copying_source_storage_key",
        "temporary",
        _package_share_copying_source,
    ),
    ObjectReferenceRoot(
        "agent_execution_requests.active_staging", "temporary", _request_active_staging
    ),
    ObjectReferenceRoot("executor_leases.active_staging", "temporary", _lease_active_staging),
    ObjectReferenceRoot(
        "node_memo_object_refs.active_storage_key", "permanent", probe_node_memo_object_refs
    ),
)


def probe_object_reference_roots(
    conn: Any,
    storage_keys: list[str],
    ignored_material_ids: tuple[str, ...] = (),
    *,
    roots: tuple[ObjectReferenceRoot, ...] = OBJECT_REFERENCE_ROOTS,
) -> set[str]:
    candidates = list(dict.fromkeys(str(key) for key in storage_keys if str(key)))
    if not candidates:
        return set()
    wanted = set(candidates)
    found: set[str] = set()
    for root in roots:
        found.update(root.probe_tx(conn, candidates, ignored_material_ids))
        if wanted <= found:
            break
    return found & wanted


class ObjectReferenceRoots:
    def __init__(
        self,
        connect_source: ConnectSource,
        *,
        roots: tuple[ObjectReferenceRoot, ...] = OBJECT_REFERENCE_ROOTS,
    ) -> None:
        self._connect_source = connect_source
        self.roots = roots

    def existing_tx(
        self,
        conn: Any,
        storage_keys: list[str],
        ignored_material_ids: tuple[str, ...] = (),
    ) -> set[str]:
        return probe_object_reference_roots(
            conn, storage_keys, ignored_material_ids, roots=self.roots
        )

    def existing(
        self, storage_keys: list[str], *, ignored_material_ids: tuple[str, ...] = ()
    ) -> set[str]:
        if not storage_keys:
            return set()
        with read_connection(self._connect_source) as conn:
            return self.existing_tx(conn, storage_keys, ignored_material_ids)
