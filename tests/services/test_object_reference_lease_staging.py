"""Object-reference retention for lease-bound and legacy remote staging keys."""

from __future__ import annotations

import pytest

from server.app.jobs.queries.object_reference_roots import ObjectReferenceRoots
from server.app.services.job_artifact_objects import artifact_lease_staging_key
from server.app.services.s3_jobs_gc import job_staging_key_single_use
from tests.db.object_reference_roots import roots_testlib as seed


@pytest.mark.no_db
def test_lease_staging_key_is_a_single_use_gc_candidate() -> None:
    key = artifact_lease_staging_key("ws", "job", "lease", "nested/out.json")

    assert key == "jobs-staging/ws/job/lease/worker/nested/out.json"
    assert job_staging_key_single_use(key)


def test_remote_staging_roots_follow_current_lease_and_legacy_request_drain(job_db) -> None:
    with job_db.write() as conn:
        seed.seed_base(conn)
        seed.seed_lease_staging(conn, lease_id="lease-current", status="active")
        seed.seed_lease_staging(conn, lease_id="lease-old", status="released")
        legacy_key = seed.seed_request_staging(conn, state="claimed", execution_id="exec-shared")
        current_key = artifact_lease_staging_key(seed.WS, seed.JOB_ID, "lease-current", "out.json")
        old_key = artifact_lease_staging_key(seed.WS, seed.JOB_ID, "lease-old", "out.json")
        roots = ObjectReferenceRoots(job_db)

        assert roots.existing_tx(conn, [current_key, old_key, legacy_key]) == {
            current_key,
            legacy_key,
        }

        conn.execute(
            "update agent_execution_requests set state='done' where execution_id='exec-shared'"
        )
        assert roots.existing_tx(conn, [legacy_key]) == set()

        conn.execute("update executor_leases set status='released' where id='lease-current'")
        assert roots.existing_tx(conn, [current_key, old_key]) == set()
