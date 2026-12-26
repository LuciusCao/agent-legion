from __future__ import annotations

import json

from server.app.jobs.queries.package_lifecycle import create_target_delete_operation
from server.app.jobs.queries.package_share_run_pins import (
    inherit_package_replay_freeze,
    make_package_share_freeze,
    validate_replay_package_inputs_tx,
)
from tests.fakes.storage import FakeObjectStorage
from tests.services.package_shares.helpers import (
    SOURCE_WS,
    TARGET_WS,
    materials,
    ready_package,
    share,
    share_service,
)


def test_copying_shared_resource_defers_owned_material_release(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _jobs, _ = ready_package(job_db, settings, storage, [b"shared-root"])
    share(share_service(job_db, storage), package["package_id"])
    with job_db.write() as conn:
        member = conn.execute(
            """
            select mat.id, mat.storage_key, mat.upload_generation, mat.object_etag
            from material_bundle_members m join materials mat on mat.id=m.material_id
            limit 1
            """
        ).fetchone()
        conn.execute(
            "insert into shared_resources(id, owner_workspace_id, name, create_token,"
            " create_request_hash, created_by) values"
            " ('package-release-resource', %s, 'shared', 'token', 'request', 'actor')",
            (TARGET_WS,),
        )
        conn.execute(
            "insert into shared_resource_versions(id, resource_id, version, status, source_type,"
            " source_id, source_workspace_id, source_snapshot_json, manifest_hash,"
            " idempotency_key, request_hash, created_by) values"
            " ('package-release-version', 'package-release-resource', 1, 'copying', 'material',"
            " %s, %s, '{}', 'manifest', 'token', 'request', 'actor')",
            (member["id"], TARGET_WS),
        )
        conn.execute(
            "insert into shared_resource_files(id, version_id, ordinal, path, sha256, size_bytes,"
            " storage_key, source_storage_key, source_material_id, source_upload_generation,"
            " source_etag) values"
            " ('package-release-file', 'package-release-version', 0, 'result.json', %s, 1,"
            " 'shared-resources/package-release/version/g0/file', %s, %s, %s, %s)",
            (
                "0" * 64,
                member["storage_key"],
                member["id"],
                member["upload_generation"],
                member["object_etag"],
            ),
        )

    operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package["package_id"],
        TARGET_WS,
        expected_generation=1,
        requested_by="target-editor",
        idempotency_key="delete-with-shared-copy",
    )
    pending = job_db.release_package_lifecycle_operation(operation_id)

    assert pending["status"] == "pending"
    assert pending["pending_count"] == 1
    assert str(member["storage_key"]) in job_db.existing_object_storage_keys(
        [str(member["storage_key"])]
    )
    with job_db.write() as conn:
        conn.execute(
            "update shared_resource_versions set status='ready' where id='package-release-version'"
        )
    completed = job_db.release_package_lifecycle_operation(operation_id)
    assert completed["status"] == "completed"
    assert completed["released_count"] == 2
    assert len(materials(job_db)) == 0


def test_accepted_run_freeze_without_job_chunk_keeps_every_pinned_input(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _jobs, _ = ready_package(job_db, settings, storage, [b"run-only-pin"])
    receipt = share(share_service(job_db, storage), package["package_id"])
    bundle_id = receipt["bundles"][0]["id"]
    with job_db.write() as conn:
        for run_id, kind, identity in (
            ("run-only-material", "material", receipt["manifest_material_id"]),
            ("run-only-bundle", "bundle", bundle_id),
        ):
            conn.execute(
                "insert into runs(id, workspace_id, source_kind, frozen_pins_json)"
                " values (%s, %s, 'test', %s)",
                (
                    run_id,
                    TARGET_WS,
                    json.dumps(
                        {"package_shares": {"inputs": [{"type": kind, "id": identity, "pins": []}]}}
                    ),
                ),
            )

    operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package["package_id"],
        TARGET_WS,
        expected_generation=1,
        requested_by="target-editor",
        idempotency_key="delete-with-run-only-pins",
    )
    pending = job_db.release_package_lifecycle_operation(operation_id)

    assert pending["status"] == "pending"
    assert pending["pending_count"] == 2
    assert len(materials(job_db)) == 2
    with job_db.write() as conn:
        conn.execute("delete from runs where workspace_id=%s", (TARGET_WS,))
    completed = job_db.release_package_lifecycle_operation(operation_id)
    assert completed["status"] == "completed"
    assert completed["released_count"] == 2
    assert materials(job_db) == []


def test_quality_replay_inherits_original_freeze_after_target_delete(job_db, settings) -> None:
    storage = FakeObjectStorage()
    package, _jobs, _ = ready_package(job_db, settings, storage, [b"replay-pin"])
    receipt = share(share_service(job_db, storage), package["package_id"])
    bundle_id = receipt["bundles"][0]["id"]
    document = {"type": "bundle", "bundle_id": bundle_id}
    freeze = make_package_share_freeze(
        [
            {
                "type": "bundle",
                "id": bundle_id,
                "pins": [{"share_id": receipt["id"], "target_generation": 1}],
            }
        ]
    )
    with job_db.write() as conn:
        conn.execute(
            "insert into runs(id, workspace_id, source_kind, frozen_pins_json)"
            " values ('original-package-run', %s, 'test', %s)",
            (TARGET_WS, json.dumps({"package_shares": freeze})),
        )
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id, run_id, input_json)"
            " values ('original-package-job', %s, 'test', 'original',"
            " 'original-package-run', %s)",
            (TARGET_WS, json.dumps(document)),
        )
        original = conn.execute("select * from jobs where id='original-package-job'").fetchone()

    operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package["package_id"],
        TARGET_WS,
        expected_generation=1,
        requested_by="target-editor",
        idempotency_key="delete-with-quality-replay",
    )
    pending = job_db.release_package_lifecycle_operation(operation_id)
    assert pending["status"] == "pending"
    assert pending["pending_count"] == 1

    inherited = inherit_package_replay_freeze(
        {"quality_replay": {"source_job_id": "original-package-job"}}, original
    )
    with job_db.write() as conn:
        validate_replay_package_inputs_tx(
            conn,
            {"workspace_id": TARGET_WS, "frozen_pins_json": json.dumps(inherited)},
            [document],
        )
        conn.execute(
            "insert into runs(id, workspace_id, source_kind, frozen_pins_json)"
            " values ('replay-package-run', %s, 'quality_replay', %s)",
            (TARGET_WS, json.dumps(inherited)),
        )
        conn.execute("delete from jobs where id='original-package-job'")
        conn.execute("delete from runs where workspace_id=%s", (TARGET_WS,))
    assert original["input_json"] == json.dumps(document)

    completed = job_db.release_package_lifecycle_operation(operation_id)
    assert completed["status"] == "completed"
    assert materials(job_db) == []
