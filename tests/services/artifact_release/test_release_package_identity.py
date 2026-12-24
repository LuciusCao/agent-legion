from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from server.app.services.job_batch_operations import operation_record
from server.app.services.job_errors import InvalidOperationError
from server.app.services.release_package_intake import ReleasePackageConflictError
from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    make_service,
    put_artifact,
    set_manifest,
)

_UNSET = object()


def _service_with_job(job_db, settings, workspace: str):
    storage = FakeObjectStorage()
    service = make_service(job_db, settings, storage)
    job = create_job(job_db, workspace, "job")
    put_artifact(job_db, storage, job, b"payload")
    set_manifest(job_db, workspace, ["result.json"])
    return service, job


def _package(service, workspace: str, job_id: str, *, key: str, name=_UNSET):
    kwargs = {} if name is _UNSET else {"name": name}
    result = service.package(
        workspace,
        [job_id],
        idempotency_key=key,
        created_by="user:identity",
        **kwargs,
    )
    return job_db_row(service, workspace, int(result["package_id"]))


def job_db_row(service, workspace: str, package_id: int):
    row = service.job_db.get_workspace_package(workspace, package_id)
    assert row is not None
    return row


def test_create_name_default_null_blank_and_duplicate_ids(job_db, settings) -> None:
    service, job = _service_with_job(job_db, settings, "identity-defaults")
    workspace = "identity-defaults"
    job_id = str(job["id"])

    omitted = _package(service, workspace, job_id, key="default-omitted")
    explicit_null = _package(service, workspace, job_id, key="default-null", name=None)
    empty = _package(service, workspace, job_id, key="blank-empty", name="")
    whitespace = _package(service, workspace, job_id, key="blank-space", name=" \u3000\t")
    duplicate = _package(service, workspace, job_id, key="blank-other-id", name="")

    assert omitted["name"] == "批次 (1个任务)"
    assert explicit_null["name"] == omitted["name"]
    assert empty["name"] == whitespace["name"] == duplicate["name"] == ""
    assert len({empty["id"], whitespace["id"], duplicate["id"]}) == 3
    legacy_document = json.dumps(
        {
            "workspace_id": workspace,
            "created_by": "user:identity",
            "job_ids": [job_id],
            "filter": None,
            "exclude_ids": [],
            "expected_manifest_revision": None,
            "expected_manifest_hash": None,
            "retry_of_package_id": None,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    assert omitted["request_hash"] == hashlib.sha256(legacy_document).hexdigest()


def test_create_name_trims_unicode_without_normalizing_and_enforces_limit(job_db, settings) -> None:
    service, job = _service_with_job(job_db, settings, "identity-unicode")
    workspace = "identity-unicode"
    job_id = str(job["id"])
    unicode_name = "  发布🚀e\u0301Ａ  "
    exact_limit = "🚀e\u0301" + "界" * 117

    named = _package(service, workspace, job_id, key="unicode", name=unicode_name)
    limited = _package(service, workspace, job_id, key="limit-120", name=exact_limit)

    assert named["name"] == unicode_name.strip()
    assert named["name"] != "发布🚀éA"
    assert len(limited["name"]) == 120
    assert limited["name"] == exact_limit
    with pytest.raises(InvalidOperationError, match="120"):
        _package(service, workspace, job_id, key="limit-121", name=exact_limit + "x")


@pytest.mark.parametrize(
    "value",
    ["bad\x00name", "bad\x1fname", "leading\ncontrol", "bad\ud800name", "\udfff"],
)
def test_create_name_rejects_controls_and_surrogates(job_db, settings, value: str) -> None:
    service, job = _service_with_job(job_db, settings, "identity-forbidden")

    with pytest.raises(InvalidOperationError, match="control|surrogate"):
        _package(
            service,
            "identity-forbidden",
            str(job["id"]),
            key="forbidden",
            name=value,
        )
    assert service.job_db.list_workspace_packages("identity-forbidden") == []


def test_name_binds_idempotency_but_replay_does_not_undo_rename(job_db, settings) -> None:
    service, job = _service_with_job(job_db, settings, "identity-idempotency")
    workspace = "identity-idempotency"
    job_id = str(job["id"])
    original = _package(service, workspace, job_id, key="same-key", name=" Original ")
    package_id = int(original["id"])

    renamed = service.update_workspace_package(workspace, package_id, name="Renamed")
    replayed = _package(service, workspace, job_id, key="same-key", name="Original")
    duplicate = _package(service, workspace, job_id, key="other-key", name="Original")

    assert renamed["name"] == "Renamed"
    assert int(replayed["id"]) == package_id
    assert replayed["name"] == "Renamed"
    assert replayed["request_hash"] == original["request_hash"]
    assert int(duplicate["id"]) != package_id
    with pytest.raises(ReleasePackageConflictError):
        _package(service, workspace, job_id, key="same-key", name="Different")


def test_patch_combines_name_and_lock_and_returns_actual_row(job_db, settings, monkeypatch) -> None:
    service, job = _service_with_job(job_db, settings, "identity-patch")
    package = _package(service, "identity-patch", str(job["id"]), key="patch", name="Before")
    package_id = int(package["id"])
    with job_db.write() as conn:
        conn.execute(
            "update workspace_packages set updated_at=current_timestamp-interval '1 day' where id=%s",
            (package_id,),
        )
    previous = job_db_row(service, "identity-patch", package_id)["updated_at"]

    def legacy_write_must_not_run(*_args, **_kwargs):
        raise AssertionError("PATCH must use one atomic update")

    monkeypatch.setattr(job_db, "update_workspace_package_name", legacy_write_must_not_run)
    monkeypatch.setattr(job_db, "update_workspace_package_locked", legacy_write_must_not_run)
    updated = service.update_workspace_package(
        "identity-patch", package_id, name="  After🚀  ", locked=True
    )
    lock_only = service.update_workspace_package("identity-patch", package_id, locked=False)

    assert updated["name"] == "After🚀"
    assert updated["locked"] == 1
    assert updated["updated_at"] > previous
    assert lock_only["name"] == "After🚀"
    assert lock_only["locked"] == 0
    cleared = service.update_workspace_package("identity-patch", package_id, name=" \u3000")
    assert cleared["name"] == ""


def _operation_row(params: dict) -> dict:
    return {
        "id": "operation-identity",
        "workspace_id": "identity-operation",
        "kind": "package",
        "status": "pending",
        "items_total": 0,
        "next_index": 0,
        "succeeded_count": 0,
        "skipped_count": 0,
        "failed_count": 0,
        "target_spec_json": json.dumps({"params": params}),
        "output_json": "{}",
        "chunk_errors_json": "[]",
        "error_message": "",
        "created_by": "user:test",
        "created_at": None,
        "updated_at": None,
        "finished_at": None,
    }


def test_operation_package_id_comes_only_from_new_package_param(job_db) -> None:
    retry = operation_record(job_db, _operation_row({"retry_of_package_id": 41}), reason_counts={})
    direct = operation_record(
        job_db,
        _operation_row({"package_id": 42, "retry_of_package_id": 41}),
        reason_counts={},
    )
    unrelated = operation_record(job_db, _operation_row({}), reason_counts={})

    assert retry["package_id"] is None
    assert direct["package_id"] == 42
    assert unrelated["package_id"] is None


def _execution_snapshot(job_db, run_id: str) -> dict:
    with job_db.read() as conn:
        run = dict(conn.execute("select * from runs where id=%s", (run_id,)).fetchone())
        jobs = [
            dict(row)
            for row in conn.execute(
                "select * from jobs where run_id=%s order by id", (run_id,)
            ).fetchall()
        ]
        lineage = [
            dict(row)
            for row in conn.execute(
                "select * from run_item_sources where run_id=%s order by job_id, id", (run_id,)
            ).fetchall()
        ]
    assert run["frozen_pins_json"]
    assert jobs and lineage
    return {"run": run, "jobs": jobs, "lineage": lineage}


def test_rename_preserves_zip_share_run_digest_and_lineage(job_db, settings) -> None:
    from server.app.services.run_batch_feeder import RunBatchFeeder
    from tests.services.package_shares.helpers import (
        SOURCE_WS,
        TARGET_WS,
        ready_package,
        share,
        share_row,
        share_service,
    )
    from tests.services.run_expansion.helpers import (
        complete_planning_with_items,
        drain_feeder,
        expansion_service,
        manifest_item,
        publish_expansion_workflow,
    )

    storage = FakeObjectStorage()
    package, source_jobs, package_service = ready_package(
        job_db, settings, storage, [b"identity-frozen"]
    )
    package_id = int(package["package_id"])
    shares = share_service(job_db, storage)
    receipt = share(shares, package_id)
    publish_expansion_workflow(job_db, TARGET_WS)
    runs = expansion_service(job_db, settings, storage)
    accepted = runs.create_run_async(
        TARGET_WS,
        workflow_key=TARGET_WS,
        items=[manifest_item(receipt, source_jobs)],
        created_by="user:test",
    )
    run_id = str(accepted["run"]["id"])
    batch = job_db.get_run_batch(run_id)
    complete_planning_with_items(
        job_db,
        settings,
        batch,
        [{"source_job_id": str(source_jobs[0]["id"]), "params": {"variant": "v-a"}}],
    )
    feeder = RunBatchFeeder(job_db, settings, materials_service=runs.materials_service)
    assert feeder.consume_once() is True
    runs.resume_run_batch(TARGET_WS, run_id)
    drain_feeder(feeder)

    zip_path = settings.packages_dir / f"workspace-{SOURCE_WS}" / str(package["package_filename"])
    before = {
        "zip": zip_path.read_bytes(),
        "objects": dict(storage.objects),
        "receipt": share_row(job_db, str(receipt["id"])),
        "execution": _execution_snapshot(job_db, run_id),
        "package": job_db_row(package_service, SOURCE_WS, package_id),
    }
    with job_db.read() as conn:
        before["target"] = dict(
            conn.execute(
                "select * from package_share_targets where source_package_id=%s", (package_id,)
            ).fetchone()
        )

    renamed = package_service.update_workspace_package(SOURCE_WS, package_id, name="  新显示名🚀  ")
    replayed_receipt = share(shares, package_id)

    after_package = job_db_row(package_service, SOURCE_WS, package_id)
    assert renamed["name"] == after_package["name"] == "新显示名🚀"
    immutable_fields = set(before["package"]) - {"name", "updated_at"}
    assert {key: after_package[key] for key in immutable_fields} == {
        key: before["package"][key] for key in immutable_fields
    }
    assert zip_path.read_bytes() == before["zip"]
    assert storage.objects == before["objects"]
    assert share_row(job_db, str(receipt["id"])) == before["receipt"]
    assert replayed_receipt == receipt
    assert _execution_snapshot(job_db, run_id) == before["execution"]
    with job_db.read() as conn:
        target = dict(
            conn.execute(
                "select * from package_share_targets where source_package_id=%s", (package_id,)
            ).fetchone()
        )
        manifest = conn.execute(
            "select storage_key from materials where id=%s", (receipt["manifest_material_id"],)
        ).fetchone()
    assert target == before["target"]
    assert json.loads(storage.objects[manifest["storage_key"]])["source_package_id"] == package_id
    assert Path(zip_path).name == f"release-package-{package_id}.zip"
