"""Full-cycle, bounded-page redundant CAS ref release regressions (#1695 P2)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from server.app.db.schema import init_db
from server.app.jobs import JobQueries
from server.app.services.artifact_store import ArtifactStore
from server.app.services.job_artifact_maintenance import release_redundant_cas_refs
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from tests.fakes.storage import FakeObjectStorage
from tests.postgres_support import TEST_DATABASE_URL

_PAYLOAD = b"full-cycle-payload"
_DIGEST = hashlib.sha256(_PAYLOAD).hexdigest()
_CURSOR_KEY = "maintenance.cas_ref_release.cursor"


@pytest.fixture(autouse=True)
def _schema() -> None:
    init_db(TEST_DATABASE_URL)


@pytest.fixture
def job_db(tmp_path: Path) -> JobQueries:
    return JobQueries(TEST_DATABASE_URL, tmp_path / "jobs")


@pytest.fixture
def storage() -> FakeObjectStorage:
    return FakeObjectStorage()


@pytest.fixture
def object_store(job_db: JobQueries, storage: FakeObjectStorage) -> JobArtifactObjectStore:
    return JobArtifactObjectStore(job_db, storage)


def _release(job_db: JobQueries, object_store: JobArtifactObjectStore, **kwargs: Any) -> int:
    kwargs.setdefault("grace_seconds", 0)
    return release_redundant_cas_refs(object_store, job_db, **kwargs)


def _seed_valid_job(job_db: JobQueries, object_store: JobArtifactObjectStore, job_id: str) -> str:
    with job_db.write() as conn:
        conn.execute(
            "insert into workspaces(id, name) values ('ws-1', 'ws') on conflict (id) do nothing"
        )
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id, title, status, storage_dir)"
            " values (%s, 'ws-1', 's', 's1', 't', 'completed', 'jobs/ws/job')",
            (job_id,),
        )
        conn.execute(
            "insert into artifacts(hash, size) values (%s, %s) on conflict (hash) do nothing",
            (_DIGEST, len(_PAYLOAD)),
        )
        conn.execute(
            "insert into artifact_refs(job_id, node_key, name, hash)"
            " values (%s, 'consumer', 'out.bin', %s)",
            (job_id, _DIGEST),
        )
        conn.execute(
            "insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes, content_hash)"
            " values (%s, 'producer', 'out.bin', %s, %s, %s)",
            (job_id, f"jobs/ws-1/{job_id}/.v/v1/out.bin", len(_PAYLOAD), _DIGEST),
        )
    assert object_store.storage is not None
    object_store.storage.objects[f"jobs/ws-1/{job_id}/.v/v1/out.bin"] = _PAYLOAD
    return job_id


def test_one_run_consumes_all_pages_and_resets_cursor(
    job_db: JobQueries,
    object_store: JobArtifactObjectStore,
    storage: FakeObjectStorage,
    tmp_path: Path,
) -> None:
    cas = ArtifactStore(tmp_path / "cas", job_db)
    assert cas.put(_PAYLOAD) == _DIGEST
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values ('ws-1', 'ws')")
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id, title, status, storage_dir, updated_at)"
            " select 'job-' || j, 'ws-1', 's', 's1', 't', 'completed', 'jobs/ws/job',"
            " now()-make_interval(hours => 1) from generate_series(1, 25) j"
        )
        conn.execute(
            "insert into artifact_refs(job_id, node_key, name, hash)"
            " select 'job-' || j, 'consumer', 'artifact-' || g || '.bin', %s"
            " from generate_series(1, 25) j, generate_series(1, 200) g",
            (_DIGEST,),
        )
        conn.execute(
            "insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes, content_hash)"
            " select 'job-' || j, 'producer', 'artifact-' || g || '.bin',"
            " 'jobs/ws-1/job-' || j || '/.v/v1/artifact-' || g || '.bin', %s, %s"
            " from generate_series(1, 25) j, generate_series(1, 200) g"
            " where g %% 10 <> 0",
            (len(_PAYLOAD), _DIGEST),
        )
    for job in range(1, 26):
        for artifact in range(1, 201):
            if artifact % 10 > 1:
                key = f"jobs/ws-1/job-{job}/.v/v1/artifact-{artifact}.bin"
                storage.objects[key] = _PAYLOAD
    head_calls = 0
    real_head = storage.head_object

    def _counting_head(key: str) -> Any:
        nonlocal head_calls
        head_calls += 1
        return real_head(key)

    storage.head_object = _counting_head  # type: ignore[method-assign]

    assert _release(job_db, object_store) == 4000
    assert head_calls == 4500
    assert job_db.get_global_settings_document(_CURSOR_KEY) == {}
    with job_db.read() as conn:
        remaining = conn.execute(
            "select substring(name from 'artifact-([0-9]+)')::int % 10 as kind, count(*) as n"
            " from artifact_refs group by kind order by kind"
        ).fetchall()
    assert [(int(row["kind"]), int(row["n"])) for row in remaining] == [(0, 500), (1, 500)]
    assert len(storage.objects) == 4000


def test_next_run_uses_a_new_high_watermark(
    job_db: JobQueries, object_store: JobArtifactObjectStore
) -> None:
    first = datetime.now(UTC)
    _seed_valid_job(job_db, object_store, "job-old")
    _seed_valid_job(job_db, object_store, "job-new")
    with job_db.write() as conn:
        conn.execute(
            "update jobs set updated_at=%s where id='job-old'", (first - timedelta(hours=1),)
        )
        conn.execute(
            "update jobs set updated_at=%s where id='job-new'", (first + timedelta(hours=1),)
        )

    assert _release(job_db, object_store, scan_started_at=first) == 1
    assert _release(job_db, object_store, scan_started_at=first + timedelta(hours=2)) == 1
    assert _release(job_db, object_store, scan_started_at=first + timedelta(hours=2)) == 0
    assert job_db.get_global_settings_document(_CURSOR_KEY) == {}
