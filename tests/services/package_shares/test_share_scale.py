from __future__ import annotations

from contextlib import contextmanager

import pytest

from server.app.services.job_errors import InvalidOperationError
from server.app.services.release_package_objects import ReleasePackageObjectService
from tests.fakes.storage import FakeObjectStorage
from tests.services.package_shares.helpers import (
    materials,
    seed_lightweight_package,
    seed_single_job_items,
    share,
    share_service,
)


class _TrackingConnection:
    def __init__(
        self, connection, statements: list[str], executes: list[str] | None = None
    ) -> None:
        self._connection = connection
        self._statements = statements
        self._executes = executes

    def execute(self, sql, *args, **kwargs):
        normalized = " ".join(str(sql).split())
        self._statements.append(normalized)
        if self._executes is not None:
            self._executes.append(normalized)
        return self._connection.execute(sql, *args, **kwargs)

    def executemany(self, sql, *args, **kwargs):
        self._statements.append(" ".join(str(sql).split()))
        return self._connection.executemany(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._connection, name)


def test_thousand_light_jobs_have_constant_db_round_trips_and_no_zip_rebuild(
    job_db, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package_id = seed_lightweight_package(job_db, storage, 1000)
    service = share_service(job_db, storage)
    statements: list[str] = []
    original_read = job_db.read
    original_write = job_db.write

    @contextmanager
    def tracked_read():
        with original_read() as conn:
            yield _TrackingConnection(conn, statements)

    @contextmanager
    def tracked_write():
        with original_write() as conn:
            yield _TrackingConnection(conn, statements)

    def no_zip(*_args, **_kwargs):
        raise AssertionError("Share must not rebuild or materialize the package ZIP")

    monkeypatch.setattr(job_db, "read", tracked_read)
    monkeypatch.setattr(job_db, "write", tracked_write)
    monkeypatch.setattr(ReleasePackageObjectService, "write_zip", no_zip)

    receipt = share(service, package_id)

    assert receipt["status"] == "ready"
    assert len(receipt["bundles"]) == 1000
    assert len(storage.copy_calls) == 1
    assert len(materials(job_db)) == 2
    assert len(statements) < 40, "\n".join(statements)
    assert sum("from release_package_items" in sql for sql in statements) == 1
    assert sum("join release_package_jobs" in sql for sql in statements) == 1
    assert not any("from release_package_jobs where" in sql for sql in statements)


@pytest.mark.parametrize("count", [3, 1000], ids=["small-n", "large-n"])
def test_distinct_hash_jobs_have_constant_db_round_trips(job_db, monkeypatch, count) -> None:
    storage = FakeObjectStorage()
    package_id = seed_lightweight_package(job_db, storage, count, distinct_hashes=True)
    service = share_service(job_db, storage)
    statements: list[str] = []
    executes: list[str] = []
    original_read = job_db.read
    original_write = job_db.write

    @contextmanager
    def tracked_read():
        with original_read() as conn:
            yield _TrackingConnection(conn, statements, executes)

    @contextmanager
    def tracked_write():
        with original_write() as conn:
            yield _TrackingConnection(conn, statements, executes)

    def no_zip(*_args, **_kwargs):
        raise AssertionError("Share must not rebuild or materialize the package ZIP")

    monkeypatch.setattr(job_db, "read", tracked_read)
    monkeypatch.setattr(job_db, "write", tracked_write)
    monkeypatch.setattr(ReleasePackageObjectService, "write_zip", no_zip)

    receipt = share(service, package_id)

    assert receipt["status"] == "ready"
    assert len(receipt["bundles"]) == count
    assert len(storage.copy_calls) == count
    assert len(materials(job_db)) == count + 1
    deletes = sum(
        sql.startswith(
            ("delete from materials where id=", "delete from materials as current using")
        )
        for sql in executes
    )
    inserts = sum("expires_at, object_etag)" in sql for sql in executes)
    assert len(executes) == 18, (
        f"execute={len(executes)}, intent deletes={deletes}, publish inserts={inserts}\n"
        + "\n".join(statements[:80])
    )
    assert deletes == 1
    assert inserts == 1
    assert sum("from release_package_items" in sql for sql in statements) == 1
    assert not any("from release_package_jobs where" in sql for sql in statements)


def test_single_job_over_bundle_member_limit_fails_before_any_object_io(
    job_db, monkeypatch
) -> None:
    storage = FakeObjectStorage()
    package_id = seed_single_job_items(job_db, storage, 1001)
    service = share_service(job_db, storage)

    def no_object_io(*_args, **_kwargs):
        raise AssertionError("fan-out validation must happen before object I/O")

    monkeypatch.setattr(storage, "head_object", no_object_io)
    with pytest.raises(InvalidOperationError, match="1001 bundle members"):
        share(service, package_id)

    assert storage.copy_calls == []
    assert materials(job_db) == []
    with job_db.read() as conn:
        assert conn.execute("select count(*) as n from package_shares").fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from material_bundles").fetchone()["n"] == 0
