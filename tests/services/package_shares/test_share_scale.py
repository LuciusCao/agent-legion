from __future__ import annotations

from contextlib import contextmanager

from server.app.services.release_package_objects import ReleasePackageObjectService
from tests.fakes.storage import FakeObjectStorage
from tests.services.package_shares.helpers import (
    materials,
    seed_lightweight_package,
    share,
    share_service,
)


class _TrackingConnection:
    def __init__(self, connection, statements: list[str]) -> None:
        self._connection = connection
        self._statements = statements

    def execute(self, sql, *args, **kwargs):
        self._statements.append(" ".join(str(sql).split()))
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
