from __future__ import annotations

import gzip
import hashlib
from pathlib import Path

from server.app.executors.models import LeaseClaimRequest
from server.app.jobs import JobQueries
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.node_memo import build_effective_config_document
from server.app.services.node_memo_fingerprint import (
    NodeMemoFingerprint,
    build_fingerprint,
    declared_names_in_order,
)
from server.app.services.node_memo_hit import MemoHit, MemoHitDecision, lookup_and_copy_node_memo
from server.app.services.node_memo_reuse import attach_node_memo_hit_audit
from server.app.storage_paths import resolve_job_dir
from tests.executors.node_memo_store_helpers import (
    CODE,
    SCHEMA,
    MemoCase,
    _authority,
    _case,
    _entries,
    _result,
)


def completed_case(
    job_db: JobQueries,
    tmp_path: Path,
    storage,
    *,
    inputs: tuple[str, ...] = (),
    outputs: tuple[str, ...] = ("out.json",),
    compressed: bool = False,
    workspace: MemoCase | None = None,
    production_upload: bool = False,
) -> MemoCase:
    previous_entries = len(_entries(workspace)) if workspace is not None else 0
    case = _case(
        job_db,
        tmp_path,
        inputs=inputs,
        outputs=outputs,
        workspace_id=workspace.workspace_id if workspace is not None else None,
        reuse_workspace=workspace is not None,
    )
    store = JobArtifactObjectStore(job_db, storage) if production_upload else None
    for name in outputs:
        payload = f'{{"output":"{name}"}}\n'.encode()
        if production_upload:
            local_path = case.repo.data_dir / "jobs" / case.job_id / name
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_bytes(payload)
            assert store is not None
            row = store.upload(
                workspace_id=case.workspace_id,
                job_id=case.job_id,
                node_key=case.node.key,
                name=name,
                local_path=local_path,
                lease_id=case.claimed.lease_id,
            )
            assert row is not None
        elif compressed:
            stored = gzip.compress(payload)
            version = hashlib.sha256(case.job_id.encode() + name.encode()).hexdigest()[:32]
            key = f"jobs/{case.workspace_id}/{case.job_id}/.v/{version}/{name}.gz"
            with job_db.write() as conn:
                conn.execute(
                    "insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes,"
                    " content_hash) values (%s, %s, %s, %s, %s, %s)",
                    (
                        case.job_id,
                        case.node.key,
                        name,
                        key,
                        len(stored),
                        hashlib.sha256(payload).hexdigest(),
                    ),
                )
            storage.objects[key] = stored
        else:
            row = _authority(case, name=name, payload=payload)
            storage.objects[row["storage_key"]] = payload
    assert case.repo.finish(case.claimed.lease_id, _result(case)) is True
    assert len(_entries(case)) == previous_entries + 1
    return case


def target_case(
    source: MemoCase,
    job_db: JobQueries,
    tmp_path: Path,
    *,
    inputs: tuple[str, ...] = (),
    outputs: tuple[str, ...] = ("out.json",),
) -> MemoCase:
    target = _case(
        job_db,
        tmp_path,
        inputs=inputs,
        outputs=outputs,
        workspace_id=source.workspace_id,
        reuse_workspace=True,
    )
    with job_db.write() as conn:
        conn.execute("delete from executor_leases where id=%s", (target.claimed.lease_id,))
        conn.execute(
            "update node_runs set status='failed', finished_at=current_timestamp where id=%s",
            (target.claimed.node_run_id,),
        )
        conn.execute(
            "update job_nodes set status='pending', started_at=null, finished_at=null"
            " where job_id=%s",
            (target.job_id,),
        )
        conn.execute("update jobs set status='queued' where id=%s", (target.job_id,))
    return target


def seed_stale_output(
    case: MemoCase,
    storage,
    *,
    name: str = "out.json",
    payload: bytes = b'{"output":"stale-a"}\n',
    node_key: str = "a",
) -> None:
    version = hashlib.sha256(case.job_id.encode() + name.encode() + payload).hexdigest()[:32]
    key = f"jobs/{case.workspace_id}/{case.job_id}/.v/{version}/{name}"
    storage.objects[key] = payload
    job = case.job_db.get_job(case.job_id)
    assert job is not None
    path = resolve_job_dir(job, case.repo.data_dir / "jobs") / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    with case.job_db.write() as conn:
        conn.execute(
            "insert into job_artifacts(job_id, node_key, name, storage_key, size_bytes,"
            " content_hash) values (%s, %s, %s, %s, %s, %s)",
            (
                case.job_id,
                node_key,
                name,
                key,
                len(payload),
                hashlib.sha256(payload).hexdigest(),
            ),
        )


def memo_fingerprint(case: MemoCase) -> NodeMemoFingerprint:
    document = build_effective_config_document(SCHEMA, case.effective_config, {})
    return build_fingerprint(
        workspace_id=case.workspace_id,
        node_key=case.node.key,
        code_hash=hashlib.sha256(CODE.encode()).hexdigest(),
        input_refs=case.input_refs,
        effective_config=document,
        declared_inputs=case.node.inputs,
        expected_outputs=case.node.outputs,
        capability=case.node.capability,
    )


def lookup(
    source: MemoCase,
    target: MemoCase,
    storage,
) -> MemoHitDecision:
    store = JobArtifactObjectStore(source.job_db, storage)
    return lookup_and_copy_node_memo(
        source.job_db,
        store,
        memo_fingerprint(target),
        target_job_id=target.job_id,
        expected_outputs=declared_names_in_order(target.node.outputs),
    )


def hit_request(case: MemoCase, hit: MemoHit, *, generation: int = 0) -> LeaseClaimRequest:
    with case.job_db.read() as conn:
        run = conn.execute(
            "select config_snapshot_json from node_runs where job_id=%s order by id desc limit 1",
            (case.job_id,),
        ).fetchone()
    return LeaseClaimRequest(
        executor_id="code",
        global_capacity=0,
        workspace_id=case.workspace_id,
        job_id=case.job_id,
        workflow_key=case.workspace_id,
        node_key=case.node.key,
        capability=case.node.capability,
        local_node_limit=None,
        lease_ttl_seconds=60,
        log_path=f"logs/{case.job_id}.log",
        config_snapshot_json=attach_node_memo_hit_audit(
            run["config_snapshot_json"], hit.fingerprint, hit.entry
        ),
        agent_definition_hash=hashlib.sha256(CODE.encode()).hexdigest(),
        execution_generation=generation,
        memo_hit=True,
        memo_target_etags=hit.target_etags,
    )


def real_request(case: MemoCase, *, generation: int = 0) -> LeaseClaimRequest:
    with case.job_db.read() as conn:
        run = conn.execute(
            "select config_snapshot_json from node_runs where job_id=%s order by id desc limit 1",
            (case.job_id,),
        ).fetchone()
    return LeaseClaimRequest(
        executor_id="code",
        global_capacity=10,
        workspace_id=case.workspace_id,
        job_id=case.job_id,
        workflow_key=case.workspace_id,
        node_key=case.node.key,
        capability=case.node.capability,
        local_node_limit=None,
        lease_ttl_seconds=60,
        log_path=f"logs/{case.job_id}.log",
        config_snapshot_json=run["config_snapshot_json"],
        agent_definition_hash=hashlib.sha256(CODE.encode()).hexdigest(),
        execution_generation=generation,
    )
