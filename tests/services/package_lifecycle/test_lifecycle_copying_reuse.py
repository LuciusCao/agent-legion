from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from botocore.exceptions import ClientError

from server.app.jobs.queries.package_lifecycle import create_target_delete_operation
from server.app.services.job_errors import ConflictError
from tests.fakes.storage import FakeObjectStorage
from tests.services.package_shares.helpers import (
    SOURCE_WS,
    TARGET_WS,
    ready_package,
    share,
    share_service,
)


def _copying_reuse_interleave(job_db, settings, monkeypatch, *, fail_copy: bool):
    storage = FakeObjectStorage()
    package, _jobs, package_service = ready_package(job_db, settings, storage, [b"copying-reuse"])
    service = share_service(job_db, storage)
    share(service, package["package_id"], key="generation-one-ready")
    operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package["package_id"],
        TARGET_WS,
        expected_generation=1,
        requested_by="target-editor",
        idempotency_key="delete-generation-one",
    )
    import server.app.services.package_shares.service as share_module

    original_copy = share_module.copy_material_objects
    copy_started = threading.Event()
    finish_copy = threading.Event()

    def blocked_copy(*args):
        copy_started.set()
        assert finish_copy.wait(timeout=15)
        if fail_copy:
            raise ClientError({"Error": {"Code": "InternalError"}}, "CopyObject")
        return original_copy(*args)

    monkeypatch.setattr(share_module, "copy_material_objects", blocked_copy)
    with ThreadPoolExecutor(max_workers=1) as pool:
        sharing = pool.submit(
            service.share,
            SOURCE_WS,
            package["package_id"],
            target_workspace_id=TARGET_WS,
            idempotency_key="generation-three-copying",
            created_by="user:editor",
        )
        assert copy_started.wait(timeout=15)
        with job_db.read() as conn:
            copying = conn.execute(
                """
                select s.id, s.status, s.target_generation, i.status as item_status,
                  i.target_material_id, i.target_storage_key
                from package_shares s join package_share_items i on i.share_id=s.id
                where s.idempotency_key='generation-three-copying' and i.item_kind='artifact'
                """
            ).fetchone()
        assert copying["status"] == "copying"
        assert copying["target_generation"] == 3
        assert copying["item_status"] == "pending"
        assert copying["target_material_id"]
        assert copying["target_storage_key"] == ""

        source_operation = package_service.delete_workspace_package(
            SOURCE_WS, package["package_id"]
        )
        assert source_operation["status"] == "pending"
        old_receipt = job_db.release_package_lifecycle_operation(operation_id)
        finish_copy.set()
        try:
            share_receipt = sharing.result(timeout=15)
            share_error = None
        except Exception as exc:  # The assertion below classifies the exact interleaving.
            share_receipt = None
            share_error = exc

    with job_db.read() as conn:
        current_share = conn.execute(
            "select status, error_code from package_shares where id=%s", (copying["id"],)
        ).fetchone()
        material = conn.execute(
            "select id from materials where id=%s", (copying["target_material_id"],)
        ).fetchone()
    return {
        "operation_id": operation_id,
        "source_operation_id": source_operation["id"],
        "old_receipt": old_receipt,
        "share_receipt": share_receipt,
        "share_error": share_error,
        "share_status": current_share["status"],
        "share_error_code": current_share["error_code"],
        "material_present": material is not None,
        "material_id": copying["target_material_id"],
        "service": service,
        "package": package,
    }


def test_old_delete_waits_for_copying_reused_material_and_new_receipt(
    job_db, settings, monkeypatch
) -> None:
    result = _copying_reuse_interleave(job_db, settings, monkeypatch, fail_copy=False)

    assert (result["old_receipt"]["status"], result["share_error"]) == ("pending", None)
    assert result["share_receipt"]["status"] == "ready"
    assert result["material_present"] is True

    old_receipt = job_db.release_package_lifecycle_operation(result["operation_id"])
    assert old_receipt["id"] == result["operation_id"]
    assert old_receipt["status"] == "pending"
    assert result["material_present"] is True
    source_receipt = job_db.release_package_lifecycle_operation(result["source_operation_id"])
    assert source_receipt["status"] == "completed"


def test_copy_failure_releases_old_delete_only_after_compensation(
    job_db, settings, monkeypatch
) -> None:
    result = _copying_reuse_interleave(job_db, settings, monkeypatch, fail_copy=True)

    assert result["old_receipt"]["status"] == "pending"
    assert result["share_status"] == "failed"
    assert result["share_error_code"] == "publication_failed"
    assert result["material_present"] is True

    old_receipt = job_db.release_package_lifecycle_operation(result["operation_id"])
    assert old_receipt["id"] == result["operation_id"]
    assert old_receipt["status"] == "completed"
    source_receipt = job_db.release_package_lifecycle_operation(result["source_operation_id"])
    assert source_receipt["status"] == "completed"
    with pytest.raises(ConflictError, match="tombstoned"):
        result["service"].share(
            SOURCE_WS,
            result["package"]["package_id"],
            target_workspace_id=TARGET_WS,
            idempotency_key="generation-three-copying",
            created_by="user:editor",
        )
