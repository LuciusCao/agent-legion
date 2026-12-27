from __future__ import annotations

from typing import Any

from server.app.jobs.queries.object_reference_roots import OBJECT_REFERENCE_ROOTS
from tests.db.object_reference_roots import roots_testlib as seed


class _ExplainConnection:
    def __init__(self, conn: Any, root_name: str, plans: list[tuple[str, Any]]) -> None:
        self._conn = conn
        self._root_name = root_name
        self._plans = plans

    def execute(self, sql: str, params: Any = None):
        plan = self._conn.execute("explain (format json) " + sql, params).fetchone()
        self._plans.append((self._root_name, plan["QUERY PLAN"]))
        return self._conn.execute(sql, params)


def _walk(plan: Any):
    if isinstance(plan, list):
        for item in plan:
            yield from _walk(item)
    elif isinstance(plan, dict):
        yield plan
        for key in ("Plans", "InitPlan", "SubPlan"):
            yield from _walk(plan.get(key))


def _seed_index_pages(conn: Any, count: int = 10000) -> dict[str, str]:
    seed.seed_base(conn)
    conn.execute(
        "insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes)"
        " select %s, 'node-' || g, 'out-' || g || '.json',"
        " 'jobs/roots-ws/roots-job/.v/' || lpad(g::text, 32, '0') || '/out.json', 1"
        " from generate_series(1, %s) g",
        (seed.JOB_ID, count),
    )
    conn.execute(
        "insert into materials(id, workspace_id, storage_key, status)"
        " select 'material-' || g, %s, 'roots-ws/hash/v2g0/m_' || g || '/out.json', 'ready'"
        " from generate_series(1, %s) g",
        (seed.WS, count),
    )
    package_id = int(
        conn.execute(
            "insert into workspace_packages(workspace_id, path, kind, status)"
            " values (%s, '', 'immutable', 'queued') returning id",
            (seed.WS,),
        ).fetchone()["id"]
    )
    conn.execute(
        "insert into release_package_jobs(id, package_id, seq, job_id, status)"
        " values ('package-job', %s, 1, %s, 'pending')",
        (package_id, seed.JOB_ID),
    )
    conn.execute(
        "insert into release_package_items(id, package_id, package_job_id, seq, job_id,"
        " node_key, artifact_name, entry_path, source_storage_key, source_size_bytes,"
        " storage_key, status)"
        " select 'item-' || g, %s, 'package-job', g, %s, 'node', 'artifact-' || g,"
        " 'entry-' || g, 'jobs/source/' || g, 1, 'release-packages/target/' || g, 'pending'"
        " from generate_series(1, %s) g",
        (package_id, seed.JOB_ID, count),
    )
    conn.execute(
        "insert into shared_resources(id, owner_workspace_id, name, create_token,"
        " create_request_hash, created_by) values ('resource', %s, 'shared', 'token',"
        " 'request', 'actor')",
        (seed.WS,),
    )
    conn.execute(
        "insert into shared_resource_versions(id, resource_id, version, status, source_type,"
        " source_id, source_workspace_id, source_snapshot_json, manifest_hash,"
        " idempotency_key, request_hash, created_by) values"
        " ('version', 'resource', 1, 'copying', 'material', 'source', %s, '{}',"
        " 'manifest', 'token', 'request', 'actor')",
        (seed.WS,),
    )
    conn.execute(
        "insert into shared_resource_files(id, version_id, ordinal, path, sha256, size_bytes,"
        " storage_key, source_storage_key, source_material_id, source_upload_generation,"
        " source_etag)"
        " select 'file-' || g, 'version', g, 'path-' || g, repeat('0', 64), 1,"
        " 'shared-resources/target/' || g, 'materials/source/' || g, 'source', 0, ''"
        " from generate_series(1, %s) g",
        (count,),
    )
    conn.execute(
        "insert into package_share_targets(id, source_workspace_id, source_package_id, workspace_id)"
        " values ('share-target', %s, %s, %s)",
        (seed.WS, package_id, seed.TARGET_WS),
    )
    conn.execute(
        "insert into package_shares(id, source_workspace_id, source_package_id,"
        " target_workspace_id, idempotency_key, request_hash, package_manifest_hash,"
        " status, generation, target_id, target_generation) values"
        " ('share', %s, %s, %s, 'token', 'request', 'manifest', 'copying', 1,"
        " 'share-target', 1)",
        (seed.WS, package_id, seed.TARGET_WS),
    )
    conn.execute(
        "insert into package_share_items(id, share_id, generation, seq, item_kind,"
        " source_storage_key, target_storage_key, status)"
        " select 'share-item-' || g, 'share', 1, g, 'artifact',"
        " 'release-packages/source/' || g, 'package-target/' || g, 'ready'"
        " from generate_series(1, %s) g",
        (count,),
    )
    conn.execute(
        "insert into agent_execution_requests(execution_id, workspace_id, job_id, node_key,"
        " agent_id, agent_definition_hash, node_concurrency_limit, state, queued_at, manifest_json)"
        " select 'exec-' || g, %s, %s, 'node-' || g, 'agent', 'hash', 1, 'done',"
        " current_timestamp, '{}' from generate_series(1, %s) g",
        (seed.WS, seed.JOB_ID, count),
    )
    key = seed.seed_request_staging(conn, execution_id="exec-active")
    run_id = conn.execute(
        "insert into node_runs(job_id, node_key, status) values (%s, 'node', 'running') returning id",
        (seed.JOB_ID,),
    ).fetchone()["id"]
    conn.execute(
        "insert into executor_leases(id, execution_id, executor_id, workspace_id, job_id,"
        " node_key, node_run_id, status, acquired_at, heartbeat_at, expires_at)"
        " select 'lease-' || g, 'execution-' || g, 'code', %s, %s, 'node', %s, 'released',"
        " current_timestamp, current_timestamp, current_timestamp from generate_series(1, %s) g",
        (seed.WS, seed.JOB_ID, run_id, count),
    )
    lease_key = seed.seed_lease_staging(conn)
    conn.execute(
        "insert into node_memo_entries("
        " id, workspace_id, node_key, fingerprint_version, fingerprint_hash, code_hash,"
        " input_hash, effective_config_hash, source_job_id, source_node_run_id,"
        " source_execution_generation) values"
        " ('memo-entry', %s, 'node', 1, repeat('a', 64), repeat('b', 64),"
        " repeat('c', 64), repeat('d', 64), %s, 1, 0)",
        (seed.WS, seed.JOB_ID),
    )
    conn.execute(
        "insert into node_memo_object_refs("
        " workspace_id, entry_id, name, storage_key, size_bytes, content_hash)"
        " select %s, 'memo-entry', 'memo-' || g || '.json',"
        " 'jobs/roots-ws/roots-job/.v/' || lpad(g::text, 32, '0') || '/memo.json',"
        " 1, repeat('e', 64) from generate_series(1, %s) g",
        (seed.WS, count),
    )
    conn.execute(
        "analyze job_artifacts, materials, release_package_items, workspace_packages, "
        "shared_resource_files, shared_resource_versions, package_share_items, package_shares, "
        "agent_execution_requests, executor_leases, node_memo_object_refs, node_memo_entries"
    )
    return {
        "job_artifacts.storage_key": "jobs/roots-ws/roots-job/.v/00000000000000000000000000000001/out.json",
        "materials.storage_key": "roots-ws/hash/v2g0/m_1/out.json",
        "release_package_items.storage_key": "release-packages/target/1",
        "shared_resource_files.storage_key": "shared-resources/target/1",
        "release_package_items.pending_source_storage_key": "jobs/source/1",
        "shared_resource_files.copying_source_storage_key": "materials/source/1",
        "package_share_items.copying_source_storage_key": "release-packages/source/1",
        "package_share_items.target_storage_key": "package-target/1",
        "agent_execution_requests.active_staging": key,
        "executor_leases.active_staging": lease_key,
        "node_memo_object_refs.active_storage_key": (
            "jobs/roots-ws/roots-job/.v/00000000000000000000000000000001/memo.json"
        ),
    }


def test_every_root_probe_uses_indexes_for_bounded_candidate_batches(job_db) -> None:
    plans: list[tuple[str, Any]] = []
    with job_db.write() as conn:
        keys = _seed_index_pages(conn)
        for root in OBJECT_REFERENCE_ROOTS:
            candidates = [
                keys[root.name],
                *(f"jobs-staging/missing/job/exec-{index}/out.json" for index in range(999)),
            ]
            assert len(candidates) == 1000
            found = root.probe_tx(_ExplainConnection(conn, root.name, plans), candidates, ())
            assert found == {keys[root.name]}

    assert {name for name, _ in plans} == set(keys)
    for name, plan in plans:
        sequential = [node for node in _walk(plan) if node.get("Node Type") == "Seq Scan"]
        assert not sequential, f"{name} used a sequential scan: {sequential}"
