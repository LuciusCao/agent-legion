"""Lease-bound remote artifact staging regression tests (#1695)."""

from __future__ import annotations

import gzip
import hashlib
from pathlib import Path
from typing import Any

import pytest

from server.app.agent_broker.remote_artifact_errors import RemoteArtifactUnavailable
from server.app.agent_broker.remote_artifact_support import build_artifact_uploads
from server.app.agent_broker.remote_artifacts import apply_remote_artifact_refs
from server.app.services.job_artifact_objects import (
    JobArtifactObjectStore,
    artifact_lease_staging_key,
    artifact_staging_key,
)
from tests.fakes.storage import FakeObjectStorage

WORKSPACE_ID = "ws-1"
JOB_ID = "job-1"
EXECUTION_ID = "exec-1"
OLD_LEASE_ID = "lease-1"
CURRENT_LEASE_ID = "lease-2"
NAME = "out.json"
EXTRA_NAME = "extra.json"
A = b"A" * 32
B = b"B" * 32
B_HASH = hashlib.sha256(B).hexdigest()


def _seed_current_lease(job_db) -> None:
    with job_db.write() as conn:
        conn.execute(
            "insert into workspaces(id, name) values (%s, 'ws') on conflict (id) do nothing",
            (WORKSPACE_ID,),
        )
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id, title, status, storage_dir)"
            " values (%s, %s, 's', 's1', 't', 'running', 'd')",
            (JOB_ID, WORKSPACE_ID),
        )
        # Requeue deletes L1's lease row but retains W1's failed run history.
        conn.execute(
            "insert into node_runs(job_id, node_key, status, command_json, log_path,"
            " run_dir, session_dir, started_at, finished_at) values (%s, 'node_a', 'failed',"
            " '[]', '', '', '', current_timestamp, current_timestamp)",
            (JOB_ID,),
        )
        run = conn.execute(
            "insert into node_runs(job_id, node_key, status, command_json, log_path,"
            " run_dir, session_dir, started_at) values (%s, 'node_a', 'running', '[]', '',"
            " '', '', current_timestamp) returning id",
            (JOB_ID,),
        ).fetchone()
        conn.execute(
            "insert into executor_leases(id, execution_id, executor_id, workspace_id, job_id,"
            " node_key, node_run_id, status, acquired_at, heartbeat_at, expires_at)"
            " values (%s, %s, 'agent:worker-2', %s, %s, 'node_a', %s, 'active',"
            " current_timestamp, current_timestamp, current_timestamp + interval '1 hour')",
            (CURRENT_LEASE_ID, EXECUTION_ID, WORKSPACE_ID, JOB_ID, run["id"]),
        )


def _lease_key(lease_id: str, name: str = NAME) -> str:
    return artifact_lease_staging_key(WORKSPACE_ID, JOB_ID, lease_id, name)


def _legacy_key(name: str = NAME) -> str:
    return artifact_staging_key(WORKSPACE_ID, JOB_ID, EXECUTION_ID, name)


def _stored(payload: bytes, gzip_form: bool) -> bytes:
    return gzip.compress(payload, mtime=0) if gzip_form else payload


def _ref(storage_key: str, stored: bytes) -> dict[str, Any]:
    return {"storage_key": storage_key, "size_bytes": len(stored), "content_hash": B_HASH}


def _apply(
    store: JobArtifactObjectStore,
    job_dir: Path,
    artifacts: dict[str, Any],
    *,
    expected: tuple[str, ...] = (NAME,),
    download: bool = True,
    spot_check_percent: int = 100,
) -> tuple[set[str], str | None]:
    return apply_remote_artifact_refs(
        store,
        workspace_id=WORKSPACE_ID,
        job_id=JOB_ID,
        node_key="node_a",
        job_dir=job_dir,
        expected=expected,
        output_artifacts=artifacts,
        download=download,
        execution_id=EXECUTION_ID,
        lease_id=CURRENT_LEASE_ID,
        spot_check_percent=spot_check_percent,
    )


class _LateOldLeasePut(FakeObjectStorage):
    """Inject W1's still-valid PUT immediately before W2's authority copy."""

    def __init__(self, source_key: str, late_key: str, late_bytes: bytes) -> None:
        super().__init__()
        self.source_key = source_key
        self.late_key = late_key
        self.late_bytes = late_bytes
        self.injected = False

    def copy_object(self, source_key: str, destination_key: str, *, source_etag: str = "") -> None:
        if source_key == self.source_key and not self.injected:
            self.injected = True
            self.objects[self.late_key] = self.late_bytes
        super().copy_object(source_key, destination_key, source_etag=source_etag)


@pytest.mark.parametrize("gzip_form", [False, True], ids=["raw", "gzip"])
@pytest.mark.parametrize("download", [True, False], ids=["completed", "cancelled"])
def test_old_lease_late_put_cannot_split_authority_from_verified_hash(
    job_db, tmp_path: Path, gzip_form: bool, download: bool
) -> None:
    _seed_current_lease(job_db)
    old_key = _lease_key(OLD_LEASE_ID)
    current_key = _lease_key(CURRENT_LEASE_ID) + (".gz" if gzip_form else "")
    current_extra = _lease_key(CURRENT_LEASE_ID, EXTRA_NAME) + (".gz" if gzip_form else "")
    stored_a = _stored(A, gzip_form)
    stored_b = _stored(B, gzip_form)
    assert len(stored_a) == len(stored_b)
    storage = _LateOldLeasePut(current_key, old_key + (".gz" if gzip_form else ""), stored_a)
    storage.objects[current_key] = stored_b
    storage.objects[current_extra] = stored_b
    store = JobArtifactObjectStore(job_db, storage)
    job_dir = tmp_path / "job"
    job_dir.mkdir()

    names, error = _apply(
        store,
        job_dir,
        {NAME: _ref(current_key, stored_b), EXTRA_NAME: _ref(current_extra, stored_b)},
        download=download,
    )

    assert names == {NAME, EXTRA_NAME}
    assert error is None
    assert storage.injected
    for name in (NAME, EXTRA_NAME):
        row = store.lookup(JOB_ID, name)
        assert row is not None
        assert row["content_hash"] == B_HASH
        assert storage.objects[str(row["storage_key"])] == stored_b
    assert storage.objects[current_key] == stored_b
    assert storage.objects[old_key + (".gz" if gzip_form else "")] == stored_a
    assert (job_dir / NAME).exists() is download
    if download:
        assert (job_dir / NAME).read_bytes() == B
    assert not (job_dir / EXTRA_NAME).exists()


def test_upload_specs_are_stable_per_lease_and_never_issue_execution_keys() -> None:
    storage = FakeObjectStorage()
    store = JobArtifactObjectStore(None, storage)  # type: ignore[arg-type]
    manifest = {
        "workspace_id": WORKSPACE_ID,
        "job_id": JOB_ID,
        "execution_id": EXECUTION_ID,
        "expected_outputs": [NAME],
    }

    first = build_artifact_uploads(store, manifest, lease_id=OLD_LEASE_ID)
    same_lease = build_artifact_uploads(store, manifest, lease_id=OLD_LEASE_ID)
    new_lease = build_artifact_uploads(store, manifest, lease_id=CURRENT_LEASE_ID)

    assert first == same_lease
    assert first[NAME]["storage_key"] == _lease_key(OLD_LEASE_ID)
    assert new_lease[NAME]["storage_key"] == _lease_key(CURRENT_LEASE_ID)
    assert first[NAME]["storage_key"] != new_lease[NAME]["storage_key"]
    assert _legacy_key() not in {first[NAME]["storage_key"], new_lease[NAME]["storage_key"]}


def test_same_lease_reput_and_result_retry_remain_idempotent(job_db, tmp_path: Path) -> None:
    _seed_current_lease(job_db)
    current_key = _lease_key(CURRENT_LEASE_ID)
    storage = FakeObjectStorage(objects={current_key: B})
    store = JobArtifactObjectStore(job_db, storage)
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    artifacts = {NAME: _ref(current_key, B)}

    assert _apply(store, job_dir, artifacts)[1] is None
    first_authority = str(store.lookup(JOB_ID, NAME)["storage_key"])
    storage.objects[current_key] = B
    assert _apply(store, job_dir, artifacts)[1] is None
    second_authority = str(store.lookup(JOB_ID, NAME)["storage_key"])

    assert first_authority != second_authority
    assert first_authority not in storage.objects
    assert storage.objects[second_authority] == B
    assert storage.objects[current_key] == B
    assert (job_dir / NAME).read_bytes() == B


def test_stale_lease_result_prefix_is_rejected(job_db, tmp_path: Path) -> None:
    _seed_current_lease(job_db)
    stale_key = _lease_key(OLD_LEASE_ID)
    storage = FakeObjectStorage(objects={stale_key: B})
    store = JobArtifactObjectStore(job_db, storage)
    job_dir = tmp_path / "job"
    job_dir.mkdir()

    _, error = _apply(store, job_dir, {NAME: _ref(stale_key, B)})

    assert error is not None and "unexpected artifact storage key" in error
    assert store.lookup(JOB_ID, NAME) is None
    assert storage.copy_calls == []
    assert not (job_dir / NAME).exists()


@pytest.mark.parametrize("gzip_form", [False, True], ids=["raw", "gzip"])
def test_legacy_execution_key_drains_with_etag_and_same_lease_recovery(
    job_db, tmp_path: Path, gzip_form: bool
) -> None:
    _seed_current_lease(job_db)
    legacy_key = _legacy_key() + (".gz" if gzip_form else "")
    stored_a = _stored(A, gzip_form)
    stored_b = _stored(B, gzip_form)
    assert len(stored_a) == len(stored_b)
    storage = _LateOldLeasePut(legacy_key, legacy_key, stored_a)
    storage.objects[legacy_key] = stored_b
    store = JobArtifactObjectStore(job_db, storage)
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    artifacts = {NAME: _ref(legacy_key, stored_b)}

    with pytest.raises(RemoteArtifactUnavailable) as exc_info:
        _apply(store, job_dir, artifacts)

    assert exc_info.value.status_code == 412
    assert storage.copy_calls[0][2]
    assert store.lookup(JOB_ID, NAME) is None
    assert not (job_dir / NAME).exists()

    storage.objects[legacy_key] = stored_b
    _, retry_error = _apply(store, job_dir, artifacts)

    assert retry_error is None
    row = store.lookup(JOB_ID, NAME)
    assert row is not None and row["content_hash"] == B_HASH
    assert storage.objects[str(row["storage_key"])] == stored_b
    assert (job_dir / NAME).read_bytes() == B


def test_mixed_legacy_uploaded_and_migrated_pending_refs_drain(job_db, tmp_path: Path) -> None:
    _seed_current_lease(job_db)
    legacy_key = _legacy_key()
    lease_key = _lease_key(CURRENT_LEASE_ID, EXTRA_NAME)
    storage = FakeObjectStorage(objects={legacy_key: B, lease_key: B})
    store = JobArtifactObjectStore(job_db, storage)
    job_dir = tmp_path / "job"
    job_dir.mkdir()

    _, error = _apply(
        store,
        job_dir,
        {NAME: _ref(legacy_key, B), EXTRA_NAME: _ref(lease_key, B)},
        expected=(),
        spot_check_percent=0,
    )

    assert error is None
    assert storage.opened == 1
    for name in (NAME, EXTRA_NAME):
        row = store.lookup(JOB_ID, name)
        assert row is not None and row["content_hash"] == B_HASH
        assert storage.objects[str(row["storage_key"])] == B


@pytest.mark.parametrize("download", [True, False], ids=["undeclared", "cancelled"])
def test_legacy_execution_key_never_trusts_pre_head_pollution(
    job_db, tmp_path: Path, download: bool
) -> None:
    _seed_current_lease(job_db)
    legacy_key = _legacy_key()
    storage = FakeObjectStorage(objects={legacy_key: A})
    store = JobArtifactObjectStore(job_db, storage)
    job_dir = tmp_path / "job"
    job_dir.mkdir()

    _, error = _apply(
        store,
        job_dir,
        {NAME: _ref(legacy_key, B)},
        expected=(),
        download=download,
        spot_check_percent=0,
    )

    assert error is not None and "content hash mismatch" in error
    assert storage.opened == 1
    assert storage.copy_calls == []
    assert store.lookup(JOB_ID, NAME) is None


def test_legacy_execution_key_without_etag_fails_closed(job_db, tmp_path: Path) -> None:
    _seed_current_lease(job_db)
    legacy_key = _legacy_key()
    storage = FakeObjectStorage(objects={legacy_key: B}, no_etag=True)
    store = JobArtifactObjectStore(job_db, storage)
    job_dir = tmp_path / "job"
    job_dir.mkdir()

    _, error = _apply(store, job_dir, {NAME: _ref(legacy_key, B)})

    assert error is not None and "missing verified ETags" in error
    assert store.lookup(JOB_ID, NAME) is None
    assert storage.copy_calls == []
