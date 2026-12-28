from __future__ import annotations

from typing import Any

WS = "roots-ws"
TARGET_WS = "roots-target"
JOB_ID = "roots-job"


def seed_base(conn: Any) -> None:
    conn.execute(
        "insert into workspaces(id, name) values (%s, 'Roots'), (%s, 'Target')",
        (WS, TARGET_WS),
    )
    conn.execute(
        "insert into jobs(id, workspace_id, source_type, source_id)"
        " values (%s, %s, 'test', 'roots')",
        (JOB_ID, WS),
    )


def seed_release_item(
    conn: Any,
    *,
    package_status: str = "queued",
    item_status: str = "pending",
    source_key: str = "jobs/roots-ws/roots-job/.v/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/out.json",
    target_key: str = "release-packages/roots-ws/1/item/raw",
) -> tuple[int, str]:
    seed_base(conn)
    package = conn.execute(
        "insert into workspace_packages(workspace_id, path, name, kind, status)"
        " values (%s, '', 'pending package', 'immutable', %s) returning id",
        (WS, package_status),
    ).fetchone()
    package_id = int(package["id"])
    package_job_id = f"package-job-{package_id}"
    item_id = f"package-item-{package_id}"
    conn.execute(
        "insert into release_package_jobs(id, package_id, seq, job_id, status)"
        " values (%s, %s, 1, %s, 'pending')",
        (package_job_id, package_id, JOB_ID),
    )
    conn.execute(
        "insert into release_package_items("
        " id, package_id, package_job_id, seq, job_id, artifact_name, entry_path,"
        " source_storage_key, source_size_bytes, storage_key, status)"
        " values (%s, %s, %s, 1, %s, 'out.json', 'out.json', %s, 1, %s, %s)",
        (item_id, package_id, package_job_id, JOB_ID, source_key, target_key, item_status),
    )
    return package_id, item_id


def seed_shared_version(
    conn: Any,
    *,
    status: str = "copying",
    source_key: str = "roots-ws/hash/v2g0/m_source/source.txt",
    target_key: str = "shared-resources/resource/version/g0/file",
) -> tuple[str, str]:
    seed_base(conn)
    resource_id = "shared-resource"
    version_id = "shared-version"
    file_id = "shared-file"
    conn.execute(
        "insert into shared_resources(id, owner_workspace_id, name, create_token,"
        " create_request_hash, created_by) values (%s, %s, 'shared', 'token', 'request', 'actor')",
        (resource_id, WS),
    )
    conn.execute(
        "insert into shared_resource_versions(id, resource_id, version, status, source_type,"
        " source_id, source_workspace_id, source_snapshot_json, manifest_hash,"
        " idempotency_key, request_hash, created_by) values"
        " (%s, %s, 1, %s, 'material', 'source-material', %s, '{}', 'manifest',"
        " 'token', 'request', 'actor')",
        (version_id, resource_id, "copying" if status == "ready" else status, WS),
    )
    conn.execute(
        "insert into shared_resource_files(id, version_id, ordinal, path, sha256, size_bytes,"
        " storage_key, source_storage_key, source_material_id, source_upload_generation,"
        " source_etag) values (%s, %s, 0, 'source.txt', %s, 1, %s, %s,"
        " 'source-material', 0, 'etag')",
        (file_id, version_id, "0" * 64, target_key, source_key),
    )
    if status == "ready":
        conn.execute(
            "update shared_resource_versions set status='ready' where id=%s", (version_id,)
        )
    return version_id, file_id


def seed_package_share(
    conn: Any,
    *,
    status: str = "copying",
    generation: int = 2,
    item_generation: int = 2,
    item_status: str = "pending",
    source_key: str = "release-packages/roots-ws/1/item/raw",
    source_package_id: int = 1,
    base: bool = True,
) -> str:
    if base:
        seed_base(conn)
    share_id = "package-share"
    conn.execute(
        "insert into package_share_targets(id, source_workspace_id, source_package_id, workspace_id)"
        " values ('share-target', %s, %s, %s)",
        (WS, source_package_id, TARGET_WS),
    )
    conn.execute(
        "insert into package_shares(id, source_workspace_id, source_package_id,"
        " target_workspace_id, idempotency_key, request_hash, package_manifest_hash,"
        " status, generation, target_id, target_generation) values"
        " (%s, %s, %s, %s, 'share-token', 'request', 'manifest', %s, %s, 'share-target', 1)",
        (share_id, WS, source_package_id, TARGET_WS, status, generation),
    )
    conn.execute(
        "insert into package_share_items(id, share_id, generation, seq, item_kind,"
        " source_storage_key, status) values ('share-item', %s, %s, 1, 'artifact', %s, %s)",
        (share_id, item_generation, source_key, item_status),
    )
    return share_id


def seed_request_staging(
    conn: Any, *, state: str = "claimed", execution_id: str = "exec-active"
) -> str:
    conn.execute(
        "insert into agent_execution_requests(execution_id, workspace_id, job_id, node_key,"
        " agent_id, agent_definition_hash, node_concurrency_limit, state, queued_at, manifest_json)"
        " values (%s, %s, %s, 'node', 'agent', 'hash', 1, %s, current_timestamp, '{}')",
        (execution_id, WS, JOB_ID, state),
    )
    return f"jobs-staging/{WS}/{JOB_ID}/{execution_id}/out.json"


def seed_lease_staging(
    conn: Any,
    *,
    status: str = "active",
    lease_id: str = "lease-active",
    expires_sql: str = "current_timestamp + interval '1 hour'",
) -> str:
    run = conn.execute(
        "insert into node_runs(job_id, node_key, status) values (%s, 'node', 'running') returning id",
        (JOB_ID,),
    ).fetchone()
    conn.execute(
        "insert into executor_leases(id, execution_id, executor_id, workspace_id, job_id,"
        " node_key, node_run_id, status, acquired_at, heartbeat_at, expires_at) values"
        " (%s, %s, 'code', %s, %s, 'node', %s, %s, current_timestamp, current_timestamp,"
        f" {expires_sql})",
        (lease_id, f"execution-{lease_id}", WS, JOB_ID, run["id"], status),
    )
    return f"jobs-staging/{WS}/{JOB_ID}/{lease_id}/attempt/out.json"


def seed_complete_root_set(conn: Any, *, release_source_key: str | None = None) -> dict[str, str]:
    seed_base(conn)
    keys = {
        "job_artifacts.storage_key": "jobs/roots-ws/roots-job/.v/11111111111111111111111111111111/live.json",
        "materials.storage_key": "roots-ws/hash/v2g0/m_permanent/permanent.txt",
        "release_package_items.storage_key": "release-packages/roots-ws/1/permanent/raw",
        "shared_resource_files.storage_key": "shared-resources/permanent/version/g0/file",
        "release_package_items.pending_source_storage_key": release_source_key
        or "jobs/roots-ws/roots-job/.v/22222222222222222222222222222222/pending.json",
        "shared_resource_files.copying_source_storage_key": (
            "roots-ws/hash/v2g0/m_copying/copying.txt"
        ),
        "package_share_items.copying_source_storage_key": (
            "release-packages/roots-ws/2/copying/raw"
        ),
        "package_share_items.target_storage_key": ("roots-target/hash/v2g0/m_share/target.txt"),
        "node_memo_object_refs.active_storage_key": (
            "jobs/roots-ws/roots-job/.v/33333333333333333333333333333333/memo.json"
        ),
    }
    conn.execute(
        "insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes)"
        " values (%s, 'node', 'live.json', %s, 1)",
        (JOB_ID, keys["job_artifacts.storage_key"]),
    )
    conn.execute(
        "insert into node_memo_entries("
        " id, workspace_id, node_key, fingerprint_version, fingerprint_hash, code_hash,"
        " input_hash, effective_config_hash, source_job_id, source_node_run_id,"
        " source_execution_generation) values"
        " ('memo-entry', %s, 'node', 1, %s, %s, %s, %s, %s, 1, 0)",
        (WS, "a" * 64, "b" * 64, "c" * 64, "d" * 64, JOB_ID),
    )
    conn.execute(
        "insert into node_memo_object_refs("
        " workspace_id, entry_id, name, storage_key, size_bytes, content_hash)"
        " values (%s, 'memo-entry', 'memo.json', %s, 1, %s)",
        (WS, keys["node_memo_object_refs.active_storage_key"], "e" * 64),
    )
    conn.execute(
        "insert into materials(id, workspace_id, storage_key, status)"
        " values ('permanent-material', %s, %s, 'ready')",
        (WS, keys["materials.storage_key"]),
    )
    conn.execute(
        "insert into workspace_packages(workspace_id, path, kind, status)"
        " values (%s, '', 'immutable', 'queued') returning id",
        (WS,),
    )
    package_id = int(
        conn.execute("select id from workspace_packages where workspace_id=%s", (WS,)).fetchone()[
            "id"
        ]
    )
    conn.execute(
        "insert into release_package_jobs(id, package_id, seq, job_id, status)"
        " values ('package-job', %s, 1, %s, 'pending')",
        (package_id, JOB_ID),
    )
    conn.execute(
        "insert into release_package_items(id, package_id, package_job_id, seq, job_id,"
        " artifact_name, entry_path, source_storage_key, source_size_bytes, storage_key, status)"
        " values ('release-target', %s, 'package-job', 1, %s, 'target.json', 'target.json',"
        " '', 1, %s, 'ready'),"
        " ('release-source', %s, 'package-job', 2, %s, 'pending.json', 'pending.json',"
        " %s, 1, 'release-packages/roots-ws/1/pending-target/raw', 'pending')",
        (
            package_id,
            JOB_ID,
            keys["release_package_items.storage_key"],
            package_id,
            JOB_ID,
            keys["release_package_items.pending_source_storage_key"],
        ),
    )
    conn.execute(
        "insert into shared_resources(id, owner_workspace_id, name, create_token,"
        " create_request_hash, created_by) values ('resource', %s, 'shared', 'token',"
        " 'request', 'actor')",
        (WS,),
    )
    conn.execute(
        "insert into shared_resource_versions(id, resource_id, version, status, source_type,"
        " source_id, source_workspace_id, source_snapshot_json, manifest_hash,"
        " idempotency_key, request_hash, created_by) values"
        " ('version', 'resource', 1, 'copying', 'material', 'source', %s, '{}',"
        " 'manifest', 'token', 'request', 'actor')",
        (WS,),
    )
    conn.execute(
        "insert into shared_resource_files(id, version_id, ordinal, path, sha256, size_bytes,"
        " storage_key, source_storage_key, source_material_id, source_upload_generation,"
        " source_etag) values"
        " ('target-file', 'version', 0, 'target', %s, 1, %s, '', 'source', 0, ''),"
        " ('source-file', 'version', 1, 'source', %s, 1,"
        " 'shared-resources/copying/version/g0/file', %s, 'source', 0, '')",
        (
            "0" * 64,
            keys["shared_resource_files.storage_key"],
            "1" * 64,
            keys["shared_resource_files.copying_source_storage_key"],
        ),
    )
    conn.execute(
        "insert into package_share_targets(id, source_workspace_id, source_package_id, workspace_id)"
        " values ('share-target', %s, %s, %s)",
        (WS, package_id, TARGET_WS),
    )
    conn.execute(
        "insert into package_shares(id, source_workspace_id, source_package_id,"
        " target_workspace_id, idempotency_key, request_hash, package_manifest_hash,"
        " status, generation, target_id, target_generation) values"
        " ('share', %s, %s, %s, 'token', 'request', 'manifest', 'copying', 1,"
        " 'share-target', 1)",
        (WS, package_id, TARGET_WS),
    )
    conn.execute(
        "insert into package_share_items(id, share_id, generation, seq, item_kind,"
        " source_storage_key, status) values ('share-item', 'share', 1, 1, 'artifact', %s, 'pending'),"
        " ('share-target-item', 'share', 1, 2, 'artifact', '', 'ready')",
        (keys["package_share_items.copying_source_storage_key"],),
    )
    conn.execute(
        "update package_share_items set target_storage_key=%s where id='share-target-item'",
        (keys["package_share_items.target_storage_key"],),
    )
    keys["agent_execution_requests.active_staging"] = seed_request_staging(conn)
    keys["executor_leases.active_staging"] = seed_lease_staging(conn)
    return keys
