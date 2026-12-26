from __future__ import annotations

import pytest

from server.app.jobs.queries.object_reference_roots import (
    OBJECT_REFERENCE_ROOTS,
    ObjectReferenceRoots,
)
from tests.db.object_reference_roots import roots_testlib as seed


def _keys(conn, roots: ObjectReferenceRoots, keys: list[str]) -> set[str]:
    return roots.existing_tx(conn, keys)


def test_job_artifact_and_owned_targets_are_permanent_roots(job_db) -> None:
    with job_db.write() as conn:
        keys = seed.seed_complete_root_set(conn)
        for name in (
            "job_artifacts.storage_key",
            "release_package_items.storage_key",
            "package_share_items.target_storage_key",
            "shared_resource_files.storage_key",
        ):
            root = next(root for root in OBJECT_REFERENCE_ROOTS if root.name == name)
            assert root.probe_tx(conn, [keys[name]], ()) == {keys[name]}


@pytest.mark.parametrize("status", ["uploading", "ready", "failed", "expired"])
def test_material_row_is_a_permanent_root_in_every_status(job_db, status: str) -> None:
    key = f"roots-ws/hash/v2g0/m_{status}/source.txt"
    with job_db.write() as conn:
        seed.seed_base(conn)
        conn.execute(
            "insert into materials(id, workspace_id, storage_key, status) values (%s, %s, %s, %s)",
            (f"material-{status}", seed.WS, key, status),
        )
        assert _keys(conn, ObjectReferenceRoots(job_db), [key]) == {key}


@pytest.mark.parametrize(
    ("package_status", "item_status"),
    [
        (package, item)
        for package in ("queued", "building", "ready", "ready_with_failures", "failed", "cancelled")
        for item in ("pending", "ready", "failed", "cancelled")
    ],
)
def test_release_source_root_state_matrix(job_db, package_status: str, item_status: str) -> None:
    source = "jobs/roots-ws/roots-job/.v/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/out.json"
    with job_db.write() as conn:
        seed.seed_release_item(
            conn, package_status=package_status, item_status=item_status, source_key=source
        )
        expected = (
            {source}
            if package_status in {"queued", "building"} and item_status == "pending"
            else set()
        )
        roots = ObjectReferenceRoots(
            job_db,
            roots=tuple(
                root
                for root in OBJECT_REFERENCE_ROOTS
                if root.name == "release_package_items.pending_source_storage_key"
            ),
        )
        assert _keys(conn, roots, [source]) == expected


@pytest.mark.parametrize("status", ["copying", "ready", "failed"])
def test_shared_source_root_state_matrix(job_db, status: str) -> None:
    source = "roots-ws/hash/v2g0/m_source/source.txt"
    with job_db.write() as conn:
        seed.seed_shared_version(conn, status=status, source_key=source)
        roots = ObjectReferenceRoots(
            job_db,
            roots=tuple(
                root
                for root in OBJECT_REFERENCE_ROOTS
                if root.name == "shared_resource_files.copying_source_storage_key"
            ),
        )
        assert _keys(conn, roots, [source]) == ({source} if status == "copying" else set())


@pytest.mark.parametrize("share_status", ["copying", "ready", "failed"])
@pytest.mark.parametrize("item_status", ["pending", "ready", "reused", "failed", "superseded"])
@pytest.mark.parametrize("item_generation", [1, 2])
def test_package_share_source_root_state_matrix(
    job_db, share_status: str, item_status: str, item_generation: int
) -> None:
    source = "release-packages/roots-ws/1/item/raw"
    with job_db.write() as conn:
        seed.seed_package_share(
            conn,
            status=share_status,
            generation=2,
            item_generation=item_generation,
            item_status=item_status,
            source_key=source,
        )
        roots = ObjectReferenceRoots(
            job_db,
            roots=tuple(
                root
                for root in OBJECT_REFERENCE_ROOTS
                if root.name == "package_share_items.copying_source_storage_key"
            ),
        )
        expected = {source} if share_status == "copying" and item_generation == 2 else set()
        assert _keys(conn, roots, [source]) == expected


@pytest.mark.parametrize(
    ("item_status", "expected"),
    [
        ("ready", True),
        ("reused", True),
        ("pending", False),
        ("failed", False),
        ("superseded", False),
    ],
)
def test_package_share_target_root_requires_live_receipt_item(
    job_db, item_status: str, expected: bool
) -> None:
    target = "roots-target/hash/v2g0/m_attempt/attempt.txt"
    with job_db.write() as conn:
        seed.seed_package_share(
            conn,
            status="ready",
            generation=1,
            item_generation=1,
            item_status=item_status,
        )
        conn.execute(
            "update package_share_items set target_storage_key=%s where id='share-item'",
            (target,),
        )
        roots = ObjectReferenceRoots(job_db)
        assert roots.existing_tx(conn, [target]) == ({target} if expected else set())
        if expected:
            conn.execute(
                "update package_share_items set target_released_at=current_timestamp"
                " where id='share-item'"
            )
            assert roots.existing_tx(conn, [target]) == set()


@pytest.mark.parametrize("state", ["queued", "claimed", "reporting", "done", "cancelled"])
def test_remote_staging_root_state_matrix(job_db, state: str) -> None:
    with job_db.write() as conn:
        seed.seed_base(conn)
        key = seed.seed_request_staging(conn, state=state)
        roots = ObjectReferenceRoots(
            job_db,
            roots=tuple(
                root
                for root in OBJECT_REFERENCE_ROOTS
                if root.name == "agent_execution_requests.active_staging"
            ),
        )
        expected = {key} if state in {"queued", "claimed", "reporting"} else set()
        assert _keys(conn, roots, [key]) == expected


@pytest.mark.parametrize("status", ["active", "released", "expired"])
def test_lease_staging_root_state_matrix(job_db, status: str) -> None:
    with job_db.write() as conn:
        seed.seed_base(conn)
        key = seed.seed_lease_staging(
            conn, status=status, expires_sql="current_timestamp - interval '1 hour'"
        )
        roots = ObjectReferenceRoots(
            job_db,
            roots=tuple(
                root
                for root in OBJECT_REFERENCE_ROOTS
                if root.name == "executor_leases.active_staging"
            ),
        )
        assert _keys(conn, roots, [key]) == ({key} if status == "active" else set())


def test_staging_root_requires_exact_workspace_job_and_execution_identity(job_db) -> None:
    with job_db.write() as conn:
        seed.seed_base(conn)
        key = seed.seed_request_staging(conn)
        foreign = [
            key.replace(seed.WS, "other-ws"),
            key.replace(seed.JOB_ID, "other-job"),
            key.replace("exec-active", "other-execution"),
            "jobs-staging/hash/v2g0/m_material/source.txt",
            "jobs-staging/not-enough-segments",
        ]
        roots = ObjectReferenceRoots(job_db)
        assert _keys(conn, roots, foreign) == set()
        assert _keys(conn, roots, [key]) == {key}


@pytest.mark.parametrize("removed", [root.name for root in OBJECT_REFERENCE_ROOTS])
def test_each_registered_root_removal_mutation_loses_exactly_its_reference(
    job_db, removed: str
) -> None:
    with job_db.write() as conn:
        keys = seed.seed_complete_root_set(conn)
        candidates = list(keys.values())
        full = ObjectReferenceRoots(job_db)
        reduced = ObjectReferenceRoots(
            job_db, roots=tuple(root for root in OBJECT_REFERENCE_ROOTS if root.name != removed)
        )
        assert _keys(conn, full, candidates) == set(candidates)
        remaining = _keys(conn, reduced, candidates)
        assert keys[removed] not in remaining
        assert remaining == set(candidates) - {keys[removed]}


def test_material_owner_exclusion_does_not_exclude_copying_shared_source(job_db) -> None:
    material_id = "source-material"
    key = "roots-ws/hash/v2g0/m_source/source.txt"
    with job_db.write() as conn:
        version_id, _ = seed.seed_shared_version(conn, source_key=key)
        conn.execute(
            "insert into materials(id, workspace_id, storage_key, status)"
            " values (%s, %s, %s, 'ready')",
            (material_id, seed.WS, key),
        )
        roots = ObjectReferenceRoots(job_db)
        assert roots.existing_tx(conn, [key], ignored_material_ids=(material_id,)) == {key}
        conn.execute(
            "update shared_resource_versions set status='failed' where id=%s", (version_id,)
        )
        assert roots.existing_tx(conn, [key], ignored_material_ids=(material_id,)) == set()
