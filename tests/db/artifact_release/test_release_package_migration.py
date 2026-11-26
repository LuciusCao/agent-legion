from __future__ import annotations

import psycopg
import pytest

from server.app.db.schema import SCHEMA_VERSION
from server.app.jobs.queries.artifact_key_gc import (
    load_all_object_storage_keys,
    load_existing_object_storage_keys,
)


def _intent(job_db, workspace_id: str = "release-db") -> tuple[dict, dict, dict]:
    if job_db.get_workspace(workspace_id) is None:
        job_db.create_workspace(workspace_id)
    package_job = {
        "id": "package-job-1",
        "seq": 0,
        "job_id": "source-job-1",
        "source_id": "source",
        "workflow_revision_id": "revision-1",
        "workflow_definition_hash": "definition-hash",
        "workflow_snapshot_json": '{"nodes":{}}',
        "job_snapshot": {"id": "source-job-1"},
        "status": "pending",
        "reason_code": None,
        "message": None,
    }
    package, created = job_db.create_release_package_intent(
        workspace_id=workspace_id,
        idempotency_key="db-intent",
        request_hash="request-hash",
        manifest={
            "id": "",
            "revision": 0,
            "artifact_names": ["result.json"],
            "manifest_hash": "manifest-hash",
        },
        jobs=[package_job],
        items=[
            {
                "package_job_id": "package-job-1",
                "seq": 0,
                "job_id": "source-job-1",
                "workflow_revision_id": "revision-1",
                "node_key": "produce",
                "artifact_name": "result.json",
                "artifact_version": "attempt-1",
                "entry_path": "source-job-1/result.json",
                "source_storage_key": "jobs/ws/source/.v/attempt/result.json",
                "source_size_bytes": 1,
                "source_content_hash": "source-hash",
            }
        ],
        created_by="user:db",
    )
    assert created is True
    item = job_db.list_release_package_items(int(package["id"]))[0]
    return package, package_job, item


def test_fresh_v109_schema_and_legacy_rows_have_no_synthetic_content(job_db) -> None:
    assert SCHEMA_VERSION == 109
    job_db.create_workspace("release-legacy-db")
    legacy_id = job_db.insert_workspace_package(
        "release-legacy-db", "packages/workspace-release-legacy-db/legacy.zip", job_count=2
    )
    with job_db.read() as conn:
        migration = conn.execute("select name from schema_migrations where version=109").fetchone()
        legacy = conn.execute(
            "select kind, status, release_manifest_revision, package_manifest_hash"
            " from workspace_packages where id=%s",
            (legacy_id,),
        ).fetchone()
        triggers = {
            row["tgname"]
            for row in conn.execute(
                "select tgname from pg_trigger where tgname like '%release%immutable%'"
            ).fetchall()
        }
    assert migration["name"] == "release_packages"
    assert dict(legacy) == {
        "kind": "legacy",
        "status": "ready",
        "release_manifest_revision": -1,
        "package_manifest_hash": "",
    }
    assert job_db.list_release_package_jobs(legacy_id) == []
    assert job_db.list_release_package_items(legacy_id) == []
    assert triggers == {
        "release_package_items_immutable",
        "release_package_jobs_immutable",
        "workspace_packages_release_immutable",
        "workspace_release_manifests_immutable",
    }


def test_sql_identity_guards_raw_hash_single_assignment_and_cascade(job_db) -> None:
    package, package_job, item = _intent(job_db)
    package_id = int(package["id"])
    with (
        pytest.raises(psycopg.DatabaseError, match="release package identity is immutable"),
        job_db.write() as conn,
    ):
        conn.execute(
            "update workspace_packages set id=%s where id=%s",
            (package_id + 10000, package_id),
        )
    with (
        pytest.raises(psycopg.DatabaseError, match="job identity is immutable"),
        job_db.write() as conn,
    ):
        conn.execute(
            "update release_package_jobs set job_id='rewritten' where id=%s",
            (package_job["id"],),
        )
    with (
        pytest.raises(psycopg.DatabaseError, match="item identity is immutable"),
        job_db.write() as conn,
    ):
        conn.execute(
            "update release_package_items set artifact_name='rewritten.json' where id=%s",
            (item["id"],),
        )
    with job_db.write() as conn:
        conn.execute(
            "update release_package_items set content_hash='raw-hash', size_bytes=1 where id=%s",
            (item["id"],),
        )
        conn.execute(
            "update workspace_packages set package_manifest_hash='package-hash' where id=%s",
            (package_id,),
        )
    with (
        pytest.raises(psycopg.DatabaseError, match="raw identity is immutable"),
        job_db.write() as conn,
    ):
        conn.execute(
            "update release_package_items set content_hash='other-hash' where id=%s",
            (item["id"],),
        )
    with (
        pytest.raises(psycopg.DatabaseError, match="manifest hash is immutable"),
        job_db.write() as conn,
    ):
        conn.execute(
            "update workspace_packages set package_manifest_hash='other-hash' where id=%s",
            (package_id,),
        )
    with (
        pytest.raises(psycopg.DatabaseError, match="items are append-only"),
        job_db.write() as conn,
    ):
        conn.execute("delete from release_package_items where id=%s", (item["id"],))

    with job_db.read() as conn:
        referenced = load_all_object_storage_keys(conn)
        existing = load_existing_object_storage_keys(conn, [item["storage_key"], "missing"])
    assert item["storage_key"] in referenced
    assert existing == {item["storage_key"]}
    with job_db.write() as conn:
        conn.execute("delete from workspace_packages where id=%s", (package_id,))
    assert job_db.list_release_package_jobs(package_id) == []
    assert job_db.list_release_package_items(package_id) == []
    with job_db.read() as conn:
        assert load_existing_object_storage_keys(conn, [item["storage_key"]]) == set()
