from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from botocore.exceptions import ClientError

from server.app.jobs.queries.package_lifecycle import create_target_delete_operation
from server.app.jobs.queries.package_shares import PackageShareQueries
from server.app.services.job_errors import ConflictError
from tests.fakes.storage import FakeObjectStorage
from tests.helpers.pg_waits import backend_pid, wait_until_blocked_by
from tests.services.artifact_release.release_package_helpers import make_service
from tests.services.package_shares.helpers import (
    SOURCE_WS,
    TARGET_WS,
    ready_package,
    seed_lightweight_package,
    share,
    share_service,
)


def _seed_package(job_db, settings, storage, package_kind: str):
    if package_kind == "built":
        package, _jobs, package_service = ready_package(
            job_db, settings, storage, [b"preclaim-reuse"]
        )
        return int(package["package_id"]), package_service
    package_id = seed_lightweight_package(job_db, storage, 1, id_prefix="preclaim-light")
    return package_id, make_service(job_db, settings, storage)


def _delete_first_interleave(job_db, settings, monkeypatch, *, package_kind: str):
    storage = FakeObjectStorage()
    package_id, package_service = _seed_package(job_db, settings, storage, package_kind)
    service = share_service(job_db, storage)
    first = share(service, package_id, key="preclaim-generation-one")
    with job_db.read() as conn:
        reused_id = str(
            conn.execute(
                "select target_material_id from package_share_items"
                " where share_id=%s and item_kind='artifact'",
                (first["id"],),
            ).fetchone()["target_material_id"]
        )
    operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package_id,
        TARGET_WS,
        expected_generation=1,
        requested_by="target-editor",
        idempotency_key=f"preclaim-delete-{package_kind}",
    )

    import server.app.services.package_shares.service as share_module

    original_claim = service._queries.claim
    original_copy = share_module.copy_material_objects
    plan_ready = threading.Event()
    accept_claim = threading.Event()
    claim_done = threading.Event()
    copy_started = threading.Event()
    finish_copy = threading.Event()
    outcome = {"claim_error": None, "claim_generation": None}

    def paused_claim(plan, **kwargs):
        assert reused_id in plan.reuse.values()
        plan_ready.set()
        assert accept_claim.wait(timeout=15)
        try:
            claimed = original_claim(plan, **kwargs)
            outcome["claim_generation"] = int(claimed[0]["target_generation"])
            return claimed
        except Exception as exc:
            outcome["claim_error"] = exc
            raise
        finally:
            claim_done.set()

    def blocked_copy(*args):
        copy_started.set()
        assert finish_copy.wait(timeout=15)
        return original_copy(*args)

    monkeypatch.setattr(service._queries, "claim", paused_claim)
    monkeypatch.setattr(share_module, "copy_material_objects", blocked_copy)
    with ThreadPoolExecutor(max_workers=1) as pool:
        sharing = pool.submit(
            service.share,
            SOURCE_WS,
            package_id,
            target_workspace_id=TARGET_WS,
            idempotency_key=f"preclaim-generation-three-{package_kind}",
            created_by="user:editor",
        )
        assert plan_ready.wait(timeout=15)
        old_receipt = job_db.release_package_lifecycle_operation(operation_id)
        accept_claim.set()
        assert claim_done.wait(timeout=15)
        if outcome["claim_generation"] is not None:
            assert copy_started.wait(timeout=15)
        source_operation = package_service.delete_workspace_package(SOURCE_WS, package_id)
        finish_copy.set()
        try:
            sharing.result(timeout=15)
            share_error = None
        except Exception as exc:
            share_error = exc

    try:
        share(
            service,
            package_id,
            key=f"preclaim-generation-three-{package_kind}",
        )
        retry_error = None
    except Exception as exc:
        retry_error = exc
    with job_db.read() as conn:
        current = conn.execute(
            "select status, error_code from package_shares where source_package_id=%s"
            " and idempotency_key=%s",
            (package_id, f"preclaim-generation-three-{package_kind}"),
        ).fetchone()
        target = conn.execute(
            "select generation from package_share_targets where source_package_id=%s",
            (package_id,),
        ).fetchone()
        source = conn.execute(
            "select tombstoned_at from workspace_packages where id=%s", (package_id,)
        ).fetchone()
        material = conn.execute("select 1 from materials where id=%s", (reused_id,)).fetchone()
    return {
        **outcome,
        "old_receipt": old_receipt,
        "source_status": source_operation["status"],
        "share_error": share_error,
        "share_status": None if current is None else current["status"],
        "share_error_code": None if current is None else current["error_code"],
        "target_generation": int(target["generation"]),
        "source_tombstoned": source["tombstoned_at"] is not None,
        "material_present": material is not None,
        "retry_error": retry_error,
    }


@pytest.mark.parametrize("package_kind", ["built", "lightweight"])
def test_delete_before_claim_rejects_stale_reuse_before_acceptance(
    job_db, settings, monkeypatch, package_kind: str
) -> None:
    result = _delete_first_interleave(job_db, settings, monkeypatch, package_kind=package_kind)

    assert result["old_receipt"]["status"] == "completed"
    assert (
        type(result["claim_error"]).__name__,
        result["claim_generation"],
        result["share_status"],
        result["share_error_code"],
        result["material_present"],
        str(result["retry_error"]),
    ) == (
        "ConflictError",
        None,
        None,
        None,
        False,
        "A tombstoned package cannot create new Shares",
    )
    assert "not ready or changed" in str(result["claim_error"])
    assert result["share_error"] is result["claim_error"]
    assert result["target_generation"] == 2
    assert result["source_tombstoned"] is True


def _claim_first_interleave(job_db, settings, monkeypatch, *, package_kind: str, fail_copy: bool):
    storage = FakeObjectStorage()
    package_id, package_service = _seed_package(job_db, settings, storage, package_kind)
    service = share_service(job_db, storage)
    first = share(service, package_id, key=f"claim-first-generation-one-{package_kind}")
    with job_db.read() as conn:
        reused_id = str(
            conn.execute(
                "select target_material_id from package_share_items"
                " where share_id=%s and item_kind='artifact'",
                (first["id"],),
            ).fetchone()["target_material_id"]
        )
    operation_id = create_target_delete_operation(
        job_db,
        SOURCE_WS,
        package_id,
        TARGET_WS,
        expected_generation=1,
        requested_by="target-editor",
        idempotency_key=f"claim-first-delete-{package_kind}-{fail_copy}",
    )

    import server.app.services.package_shares.service as share_module

    original_insert = PackageShareQueries._insert_items_tx
    original_copy = share_module.copy_material_objects
    claim_paused = threading.Event()
    accept_claim = threading.Event()
    copy_started = threading.Event()
    finish_copy = threading.Event()
    claim_pids = []
    drain_outcome = []
    drain_errors = []

    def paused_insert(conn, items):
        claim_pids.append(backend_pid(conn))
        claim_paused.set()
        assert accept_claim.wait(timeout=15)
        return original_insert(conn, items)

    def blocked_copy(*args):
        copy_started.set()
        assert finish_copy.wait(timeout=15)
        if fail_copy:
            raise ClientError({"Error": {"Code": "InternalError"}}, "CopyObject")
        return original_copy(*args)

    def drain_old_delete():
        try:
            drain_outcome.append(job_db.release_package_lifecycle_operation(operation_id))
        except Exception as exc:
            drain_errors.append(exc)

    monkeypatch.setattr(PackageShareQueries, "_insert_items_tx", staticmethod(paused_insert))
    monkeypatch.setattr(share_module, "copy_material_objects", blocked_copy)
    with ThreadPoolExecutor(max_workers=1) as pool:
        sharing = pool.submit(
            service.share,
            SOURCE_WS,
            package_id,
            target_workspace_id=TARGET_WS,
            idempotency_key=f"claim-first-generation-three-{package_kind}-{fail_copy}",
            created_by="user:editor",
        )
        assert claim_paused.wait(timeout=15)
        deleting = threading.Thread(target=drain_old_delete)
        deleting.start()
        wait_until_blocked_by(claim_pids[0], thread=deleting)
        accept_claim.set()
        assert copy_started.wait(timeout=15)
        deleting.join(timeout=15)
        assert not deleting.is_alive()
        assert not drain_errors
        source_operation = package_service.delete_workspace_package(SOURCE_WS, package_id)
        finish_copy.set()
        try:
            share_receipt = sharing.result(timeout=15)
            share_error = None
        except Exception as exc:
            share_receipt = None
            share_error = exc

    with job_db.read() as conn:
        current = conn.execute(
            "select id, status, error_code from package_shares"
            " where source_package_id=%s and idempotency_key=%s",
            (
                package_id,
                f"claim-first-generation-three-{package_kind}-{fail_copy}",
            ),
        ).fetchone()
        material = conn.execute("select 1 from materials where id=%s", (reused_id,)).fetchone()
    assert current is not None
    return {
        "operation_id": operation_id,
        "source_operation_id": source_operation["id"],
        "old_receipt": drain_outcome[0],
        "source_status": source_operation["status"],
        "share_receipt": share_receipt,
        "share_error": share_error,
        "share_status": current["status"],
        "share_error_code": current["error_code"],
        "material_present": material is not None,
        "service": service,
        "package_id": package_id,
        "idempotency_key": f"claim-first-generation-three-{package_kind}-{fail_copy}",
    }


@pytest.mark.parametrize("package_kind", ["built", "lightweight"])
def test_claim_before_delete_blocks_drain_and_publishes_after_tombstone(
    job_db, settings, monkeypatch, package_kind: str
) -> None:
    result = _claim_first_interleave(
        job_db, settings, monkeypatch, package_kind=package_kind, fail_copy=False
    )

    assert result["old_receipt"]["status"] == "pending"
    assert result["source_status"] == "pending"
    assert result["share_error"] is None
    assert result["share_receipt"]["status"] == "ready"
    assert result["material_present"] is True
    old_retry = job_db.release_package_lifecycle_operation(result["operation_id"])
    assert old_retry["status"] == "pending"
    source_receipt = job_db.release_package_lifecycle_operation(result["source_operation_id"])
    assert source_receipt["status"] == "completed"


@pytest.mark.parametrize("package_kind", ["built", "lightweight"])
def test_claim_before_delete_failure_releases_after_compensation(
    job_db, settings, monkeypatch, package_kind: str
) -> None:
    result = _claim_first_interleave(
        job_db, settings, monkeypatch, package_kind=package_kind, fail_copy=True
    )

    assert result["old_receipt"]["status"] == "pending"
    assert result["source_status"] == "pending"
    assert result["share_status"] == "failed"
    assert result["share_error_code"] == "publication_failed"
    assert result["material_present"] is True
    old_retry = job_db.release_package_lifecycle_operation(result["operation_id"])
    assert old_retry["status"] == "completed"
    source_receipt = job_db.release_package_lifecycle_operation(result["source_operation_id"])
    assert source_receipt["status"] == "completed"
    with pytest.raises(ConflictError, match="tombstoned"):
        share(result["service"], result["package_id"], key=result["idempotency_key"])
