from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from server.app.executors.leases import ExecutorLeaseRepository
from server.app.jobs import JobQueries
from server.app.jobs.queries.node_memo import NodeMemoQueriesMixin
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_rerun import JobRerunService
from server.app.services.node_memo import build_effective_config_document
from server.app.services.node_memo_fingerprint import build_fingerprint
from server.app.services.node_memo_reuse import memo_force_recompute
from server.app.workflow_worker.ready_cache import evaluate_job_ready
from server.app.workflows.definition import workflow_definition_from_mapping
from server.app.workflows.revision_format import serialize_definition
from tests.executors.node_memo_hit_helpers import completed_case, real_request
from tests.executors.node_memo_store_helpers import CODE, SCHEMA, _authority, _entries, _result
from tests.fakes.storage import FakeObjectStorage


def _rerun_service(case, settings, storage) -> JobRerunService:
    return JobRerunService(
        case.job_db,
        case.repo,
        settings,
        object_store=JobArtifactObjectStore(case.job_db, storage),
    )


def test_force_marker_covers_only_actual_reset_closure_and_ready_candidate(
    job_db: JobQueries, settings
) -> None:
    workspace_id = "memo-force-closure"
    definition = workflow_definition_from_mapping(
        {
            "key": workspace_id,
            "label": "Memo force",
            "nodes": {
                "_start": {"type": "start"},
                "a": {"type": "code", "memoize": True, "outputs": ["a.json"]},
                "b": {
                    "type": "code",
                    "memoize": True,
                    "inputs": ["a.json"],
                    "outputs": ["b.json"],
                },
                "other": {"type": "code", "memoize": True, "outputs": ["other.json"]},
            },
            "edges": [
                {"from": "_start", "to": "a"},
                {"from": "a", "to": "b"},
                {"from": "_start", "to": "other"},
            ],
        }
    )
    with job_db.write() as conn:
        conn.execute("insert into workspaces(id, name) values (%s, 'Memo force')", (workspace_id,))
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id, status,"
            " workflow_definition_snapshot_json) values ('force-job', %s, 'test', 'force-job',"
            " 'completed', %s)",
            (workspace_id, serialize_definition(definition)),
        )
        for key in ("a", "b", "other"):
            conn.execute(
                "insert into job_nodes(job_id, node_key, status) values ('force-job', %s, 'completed')",
                (key,),
            )
    service = JobRerunService(
        job_db,
        ExecutorLeaseRepository(job_db, data_dir=settings.data_dir),
        settings,
    )

    assert (
        service.rerun(workspace_id, "force-job", "a", force_recompute=True)["status"] == "succeeded"
    )
    rows = {row["node_key"]: row for row in job_db.list_job_nodes("force-job")}
    assert rows["a"]["status"] == "pending" and memo_force_recompute(rows["a"])
    assert rows["b"]["status"] == "stale" and memo_force_recompute(rows["b"])
    assert rows["other"]["status"] == "completed" and not memo_force_recompute(rows["other"])

    job = job_db.get_job("force-job")
    candidates = evaluate_job_ready(
        SimpleNamespace(settings=settings),
        definition,
        job,
        {key: row["status"] for key, row in rows.items()},
        branch_not_applicable=set(),
        pending_shard_nodes=set(),
        memo_force_nodes=frozenset(key for key, row in rows.items() if memo_force_recompute(row)),
    )
    assert [(candidate.node.key, candidate.memo_force_recompute) for candidate in candidates] == [
        ("a", True)
    ]


def test_forced_success_adds_only_same_fingerprint_and_retains_old_source(
    job_db: JobQueries, tmp_path: Path, settings
) -> None:
    storage = FakeObjectStorage()
    case = completed_case(job_db, tmp_path, storage)
    old_entry = _entries(case)[0]

    result = _rerun_service(case, settings, storage).rerun(
        case.workspace_id, case.job_id, case.node.key, force_recompute=True
    )

    assert result["status"] == "succeeded"
    assert memo_force_recompute(job_db.get_job_node(case.job_id, case.node.key))
    claimed = case.repo.try_claim(real_request(case, generation=1))
    assert claimed is not None
    case.claimed = claimed
    assert memo_force_recompute(job_db.get_job_node(case.job_id, case.node.key))
    row = _authority(case, payload=b'{"output":"recomputed"}\n')
    storage.objects[row["storage_key"]] = b'{"output":"recomputed"}\n'
    assert case.repo.finish(claimed.lease_id, _result(case)) is True
    assert not memo_force_recompute(job_db.get_job_node(case.job_id, case.node.key))
    entries = _entries(case)
    assert len(entries) == 2
    assert entries[0]["id"] == old_entry["id"] and entries[0]["status"] == "active"
    assert entries[1]["fingerprint_hash"] == old_entry["fingerprint_hash"]
    assert entries[1]["code_hash"] == old_entry["code_hash"]
    assert entries[1]["input_hash"] == old_entry["input_hash"]
    assert entries[1]["effective_config_hash"] == old_entry["effective_config_hash"]
    assert entries[1]["source_execution_generation"] == 1


@pytest.mark.parametrize("outcome", ["failed", "cancelled", "pending_spool"])
def test_forced_unsuccessful_recompute_preserves_old_entry_without_partial_authority(
    job_db: JobQueries, tmp_path: Path, settings, outcome: str
) -> None:
    storage = FakeObjectStorage()
    case = completed_case(job_db, tmp_path, storage)
    old_entry = _entries(case)[0]
    _rerun_service(case, settings, storage).rerun(
        case.workspace_id, case.job_id, case.node.key, force_recompute=True
    )
    claimed = case.repo.try_claim(real_request(case, generation=1))
    assert claimed is not None
    case.claimed = claimed
    assert memo_force_recompute(job_db.get_job_node(case.job_id, case.node.key))

    if outcome != "pending_spool":
        assert case.repo.finish(claimed.lease_id, _result(case, outcome)) is True
        assert not memo_force_recompute(job_db.get_job_node(case.job_id, case.node.key))

    entries = _entries(case)
    assert len(entries) == 1
    assert entries[0]["id"] == old_entry["id"]
    assert entries[0]["status"] == "active"
    assert entries[0]["updated_at"] == old_entry["updated_at"]
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (case.job_id,)
            ).fetchone()["n"]
            == 0
        )
        assert conn.execute("select count(*) as n from node_memo_object_refs").fetchone()["n"] == 1
    if outcome == "pending_spool":
        assert memo_force_recompute(job_db.get_job_node(case.job_id, case.node.key))
        assert case.repo.finish(claimed.lease_id, _result(case, "cancelled")) is True
        assert not memo_force_recompute(job_db.get_job_node(case.job_id, case.node.key))


def test_force_intent_survives_orphan_recovery_until_real_terminal_finish(
    job_db: JobQueries, tmp_path: Path, settings
) -> None:
    storage = FakeObjectStorage()
    case = completed_case(job_db, tmp_path, storage)
    _rerun_service(case, settings, storage).rerun(
        case.workspace_id, case.job_id, case.node.key, force_recompute=True
    )
    claimed = case.repo.try_claim(real_request(case, generation=1))
    assert claimed is not None
    with job_db.write() as conn:
        conn.execute("delete from executor_leases where id=%s", (claimed.lease_id,))

    assert case.repo.recover_orphaned_running_jobs(datetime.now(UTC)) == [case.job_id]
    row = job_db.get_job_node(case.job_id, case.node.key)
    assert row["status"] == "pending" and memo_force_recompute(row)
    retry = case.repo.try_claim(real_request(case, generation=1))
    assert retry is not None
    assert case.repo.finish(retry.lease_id, _result(case, "cancelled")) is True
    assert not memo_force_recompute(job_db.get_job_node(case.job_id, case.node.key))
    assert len(_entries(case)) == 1


def test_force_store_failure_keeps_new_authority_and_old_entry(
    job_db: JobQueries, tmp_path: Path, settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FakeObjectStorage()
    case = completed_case(job_db, tmp_path, storage)
    old_entry = _entries(case)[0]
    _rerun_service(case, settings, storage).rerun(
        case.workspace_id, case.job_id, case.node.key, force_recompute=True
    )
    claimed = case.repo.try_claim(real_request(case, generation=1))
    assert claimed is not None
    case.claimed = claimed
    row = _authority(case, payload=b'{"output":"new-authority"}\n')
    storage.objects[row["storage_key"]] = b'{"output":"new-authority"}\n'
    original = NodeMemoQueriesMixin.create_node_memo_entry_tx

    def fail_after_insert(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("injected forced store failure")

    monkeypatch.setattr(NodeMemoQueriesMixin, "create_node_memo_entry_tx", fail_after_insert)

    assert case.repo.finish(claimed.lease_id, _result(case)) is True
    assert job_db.get_job_node(case.job_id, case.node.key)["status"] == "completed"
    assert storage.objects[row["storage_key"]] == b'{"output":"new-authority"}\n'
    entries = _entries(case)
    assert len(entries) == 1 and entries[0]["id"] == old_entry["id"]
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select storage_key from job_artifacts where job_id=%s", (case.job_id,)
            ).fetchone()["storage_key"]
            == row["storage_key"]
        )


def test_forced_success_stores_new_actual_fingerprint_without_touching_old_entry(
    job_db: JobQueries, tmp_path: Path, settings
) -> None:
    storage = FakeObjectStorage()
    case = completed_case(job_db, tmp_path, storage, inputs=("input.json",))
    old_entry = _entries(case)[0]
    _rerun_service(case, settings, storage).rerun(
        case.workspace_id, case.job_id, case.node.key, force_recompute=True
    )
    claimed = case.repo.try_claim(real_request(case, generation=1))
    assert claimed is not None
    case.claimed = claimed
    row = _authority(case, payload=b'{"output":"changed-input-result"}\n')
    storage.objects[row["storage_key"]] = b'{"output":"changed-input-result"}\n'
    changed_refs = (("input.json", f"sha256:{hashlib.sha256(b'changed-input').hexdigest()}"),)
    document = build_effective_config_document(SCHEMA, case.effective_config, {})
    expected = build_fingerprint(
        workspace_id=case.workspace_id,
        node_key=case.node.key,
        code_hash=hashlib.sha256(CODE.encode()).hexdigest(),
        input_refs=changed_refs,
        effective_config=document,
        declared_inputs=case.node.inputs,
        expected_outputs=case.node.outputs,
        capability=case.node.capability,
    )

    assert (
        case.repo.finish(
            claimed.lease_id, _result(case, "completed", node_memo_input_refs=changed_refs)
        )
        is True
    )

    entries = _entries(case)
    assert len(entries) == 2
    assert entries[0]["id"] == old_entry["id"]
    assert entries[0]["status"] == "active"
    assert entries[0]["updated_at"] == old_entry["updated_at"]
    assert entries[0]["fingerprint_hash"] == old_entry["fingerprint_hash"]
    assert entries[1]["fingerprint_hash"] == expected.fingerprint_hash
    assert entries[1]["fingerprint_hash"] != old_entry["fingerprint_hash"]
    assert entries[1]["input_hash"] == expected.input_hash
    assert entries[1]["code_hash"] == old_entry["code_hash"]
    assert entries[1]["effective_config_hash"] == old_entry["effective_config_hash"]
    with job_db.read() as conn:
        refs = conn.execute(
            "select entry_id, released_at from node_memo_object_refs order by entry_id"
        ).fetchall()
    assert len(refs) == 2 and all(row["released_at"] is None for row in refs)
    assert {row["entry_id"] for row in refs} == {entries[0]["id"], entries[1]["id"]}


def test_forced_timeout_preserves_old_entry_refs_without_partial_target_authority(
    job_db: JobQueries, tmp_path: Path, settings
) -> None:
    storage = FakeObjectStorage()
    case = completed_case(job_db, tmp_path, storage)
    old_entry = _entries(case)[0]
    _rerun_service(case, settings, storage).rerun(
        case.workspace_id, case.job_id, case.node.key, force_recompute=True
    )
    claimed = case.repo.try_claim(real_request(case, generation=1))
    assert claimed is not None
    case.claimed = claimed

    assert (
        case.repo.finish(
            claimed.lease_id,
            _result(
                case,
                "failed",
                failure_category="timeout",
                failure_detail="execution timed out",
            ),
        )
        is True
    )

    entries = _entries(case)
    assert len(entries) == 1
    assert entries[0]["id"] == old_entry["id"]
    assert entries[0]["status"] == "active"
    assert entries[0]["updated_at"] == old_entry["updated_at"]
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (case.job_id,)
            ).fetchone()["n"]
            == 0
        )
        assert (
            conn.execute(
                "select count(*) as n from node_memo_object_refs where released_at is null"
            ).fetchone()["n"]
            == 1
        )
        run = conn.execute(
            "select failure_category from node_runs where id=%s", (claimed.node_run_id,)
        ).fetchone()
    assert run["failure_category"] == "timeout"
