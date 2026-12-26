"""rerun eligibility：目标节点存在 failed 上游时拒绝。

回归场景（prod 事故）：A→B→C，B 失败，从 C 批量重跑会把 C 置 pending、
job 置 queued，但 B 保持 failed——调度器要求上游全部 completed，C 永远
不会 ready，job 卡在 queued+failed 死状态。守卫要求这种 rerun 在写入前
以 ``upstream_failed`` 跳过，单 job / batch / preview 三条路径一致。
"""

from __future__ import annotations

from typing import Any

import pytest

from server.app.executors.leases import ExecutorLeaseRepository
from server.app.services.job_artifact_mutation import JobArtifactMutationService
from server.app.services.job_operation_error import JobOperationError
from server.app.services.job_rerun import JobRerunService
from server.app.services.job_rerun.preview import batch_rerun_preview
from tests.helpers import publish_builtin_revision

_NODE_KEYS = ["intake_knowledge_points", "write_script", "review_script", "publish_content"]


@pytest.fixture
def rerun_service(job_db, settings):
    return JobRerunService(
        job_db,
        ExecutorLeaseRepository(job_db, data_dir=settings.data_dir),
        settings,
        JobArtifactMutationService(settings.jobs_dir),
    )


def _create_job(job_db, workspace_id: str, source_id: str) -> dict[str, Any]:
    batch = job_db.create_run(
        "education_video_problems_generation",
        "batch_by_ids",
        {"question_ids": [source_id]},
        workspace_id=workspace_id,
    )
    return job_db.create_job(
        workflow_key="education_video_problems_generation",
        source_type="question",
        source_id=source_id,
        run_id=batch["id"],
        title=source_id,
        node_keys=_NODE_KEYS,
        workspace_id=workspace_id,
    )


def _seed_workspace(job_db) -> str:
    ws = job_db.create_workspace("upstream-guard")
    publish_builtin_revision(job_db, str(ws["id"]))
    return str(ws["id"])


def _node_statuses(job_db, job_id: str) -> dict[str, str]:
    return {str(n["node_key"]): str(n["status"]) for n in job_db.list_job_nodes(job_id)}


def test_rerun_rejects_start_node(rerun_service, job_db):
    """`_start` 是定义层入口契约、永不执行：rerun 必须显式拒绝而不是落到
    泛泛的 "not found for job"。"""
    ws_id = _seed_workspace(job_db)
    job = _create_job(job_db, ws_id, "Q-start")

    with pytest.raises(JobOperationError) as exc_info:
        rerun_service.rerun(ws_id, job["id"], "_start")

    err = exc_info.value
    assert err.status == "failed"
    assert err.reason_code == "node_not_executable"
    assert "_start" in err.message


def test_rerun_rejects_target_with_failed_direct_upstream(rerun_service, job_db):
    ws_id = _seed_workspace(job_db)
    job = _create_job(job_db, ws_id, "Q-stuck")
    job_db.update_job_node(job["id"], "intake_knowledge_points", status="completed")
    job_db.update_job_node(job["id"], "write_script", status="failed")
    job_db.update_job_status(job["id"], "failed", "boom")

    with pytest.raises(JobOperationError) as exc_info:
        rerun_service.rerun(ws_id, job["id"], "review_script")

    err = exc_info.value
    assert err.status == "skipped"
    assert err.reason_code == "upstream_failed"
    assert "write_script" in err.message
    # 守卫必须先于任何写入：节点与 job 状态保持原样。
    assert _node_statuses(job_db, job["id"])["review_script"] == "pending"
    assert _node_statuses(job_db, job["id"])["write_script"] == "failed"
    assert str(job_db.get_job(job["id"])["status"]) == "failed"


def test_rerun_rejects_failed_transitive_upstream(rerun_service, job_db):
    ws_id = _seed_workspace(job_db)
    job = _create_job(job_db, ws_id, "Q-transitive")
    job_db.update_job_node(job["id"], "intake_knowledge_points", status="failed")
    job_db.update_job_status(job["id"], "failed", "boom")

    with pytest.raises(JobOperationError) as exc_info:
        rerun_service.rerun(ws_id, job["id"], "review_script")

    assert exc_info.value.reason_code == "upstream_failed"
    assert "intake_knowledge_points" in exc_info.value.message


def test_rerun_from_failed_node_itself_still_works(rerun_service, job_db):
    ws_id = _seed_workspace(job_db)
    job = _create_job(job_db, ws_id, "Q-rescue")
    job_db.update_job_node(job["id"], "intake_knowledge_points", status="completed")
    job_db.update_job_node(job["id"], "write_script", status="failed")
    job_db.update_job_status(job["id"], "failed", "boom")

    result = rerun_service.rerun(ws_id, job["id"], "write_script")

    assert result["status"] == "succeeded"
    statuses = _node_statuses(job_db, job["id"])
    assert statuses["write_script"] == "pending"
    assert statuses["review_script"] == "stale"
    assert statuses["publish_content"] == "stale"
    assert str(job_db.get_job(job["id"])["status"]) == "queued"


def test_rerun_from_failed_node_mode_unaffected_by_guard(rerun_service, job_db):
    """from_failed_node 救援路径：失败节点的上游必然 completed（它跑过），
    守卫不得误伤。"""
    ws_id = _seed_workspace(job_db)
    job = _create_job(job_db, ws_id, "Q-from-failed")
    job_db.update_job_node(job["id"], "intake_knowledge_points", status="completed")
    job_db.update_job_node(job["id"], "write_script", status="failed")
    job_db.update_job_status(job["id"], "failed", "boom")

    result = rerun_service.rerun(ws_id, job["id"], from_failed_node=True)

    assert result["status"] == "succeeded"
    assert result["node_key"] == "write_script"
    assert _node_statuses(job_db, job["id"])["write_script"] == "pending"


def test_batch_rerun_matches_per_job_for_failed_upstream(rerun_service, job_db):
    ws_id = _seed_workspace(job_db)
    stuck = _create_job(job_db, ws_id, "Q-batch-stuck")
    job_db.update_job_node(stuck["id"], "intake_knowledge_points", status="completed")
    job_db.update_job_node(stuck["id"], "write_script", status="failed")
    job_db.update_job_status(stuck["id"], "failed", "boom")
    healthy = _create_job(job_db, ws_id, "Q-batch-healthy")
    for key in ("intake_knowledge_points", "write_script", "review_script"):
        job_db.update_job_node(healthy["id"], key, status="completed")
    job_db.update_job_status(healthy["id"], "failed", "boom")

    results = rerun_service.batch_rerun(
        ws_id, [str(stuck["id"]), str(healthy["id"])], "review_script"
    )

    by_id = {r["job_id"]: r for r in results}
    stuck_result = by_id[str(stuck["id"])]
    assert stuck_result["status"] == "skipped"
    assert stuck_result["reason_code"] == "upstream_failed"
    assert "write_script" in str(stuck_result["message"])
    assert by_id[str(healthy["id"])]["status"] == "succeeded"


def test_preview_excludes_failed_upstream(rerun_service, job_db):
    ws_id = _seed_workspace(job_db)
    stuck = _create_job(job_db, ws_id, "Q-preview-stuck")
    job_db.update_job_node(stuck["id"], "intake_knowledge_points", status="completed")
    job_db.update_job_node(stuck["id"], "write_script", status="failed")
    healthy = _create_job(job_db, ws_id, "Q-preview-healthy")
    for key in ("intake_knowledge_points", "write_script", "review_script"):
        job_db.update_job_node(healthy["id"], key, status="completed")

    preview = batch_rerun_preview(
        rerun_service,
        ws_id,
        [str(stuck["id"]), str(healthy["id"])],
        "review_script",
    )

    assert preview == {
        "total_count": 2,
        "eligible_count": 1,
        "plans": [
            {"job_id": str(stuck["id"]), "planned_targets": []},
            {"job_id": str(healthy["id"]), "planned_targets": ["review_script"]},
        ],
    }


def _seed_implicit_job(job_db):
    """p（隐式生产者，无显式边）→ q（inputs x.json）的 workflow 与 job。"""
    from server.app.services.workflow_revisions import WorkflowRevisionService
    from server.app.workflows.definition import workflow_definition_from_dict

    definition = workflow_definition_from_dict(
        {
            "key": "wf759_guard",
            "label": "wf759_guard",
            "nodes": {
                "p": {"capability": "cap_p", "outputs": ["x.json"]},
                "q": {"capability": "cap_q", "inputs": ["x.json"], "outputs": ["y.json"]},
            },
            "edges": [],
        }
    )
    workspace = job_db.create_workspace("guard-implicit")
    WorkflowRevisionService(job_db).ensure_active_revision(workspace["id"], definition)
    batch = job_db.create_run(
        "wf759_guard", "batch_by_ids", {"ids": ["1"]}, workspace_id=workspace["id"]
    )
    job = job_db.create_job(
        workflow_key="wf759_guard",
        source_type="question",
        source_id="1",
        run_id=batch["id"],
        title="implicit-guard",
        node_keys=["p", "q"],
        workspace_id=workspace["id"],
    )
    return workspace, job


def test_rerun_rejected_when_implicit_producer_failed(rerun_service, job_db):
    """#759 自审 P1：failed-upstream 守卫走合并上游——隐式生产者 failed 时
    放行会让调度的隐式生产者屏障永久阻塞目标（job 卡死）。"""
    workspace, job = _seed_implicit_job(job_db)
    job_db.update_job_node(job["id"], "p", status="failed")

    import pytest as _pytest

    with _pytest.raises(JobOperationError) as exc_info:
        rerun_service.rerun(workspace["id"], job["id"], "q")

    assert exc_info.value.reason_code == "upstream_failed"


def test_rerun_failed_upstream_rechecked_under_mutation_lock(rerun_service, job_db, monkeypatch):
    """#759 invariant 5：锁外预检通过到取锁之间上游转 failed，锁内重查
    必须拦住（TOCTOU）。"""
    workspace_id = _seed_workspace(job_db)
    job = _create_job(job_db, workspace_id, "Q-lock-race")

    from contextlib import contextmanager

    original = job_db.lease_guarded_mutation

    @contextmanager
    def race(job_id, now, *, reject_running_nodes, revoke_reporting_nodes=None):
        # 取锁前 write_script 转 failed（无 lease 的 config-failure 路径
        # 不会被 busy 复查拦住）。
        job_db.update_job_node(job_id, "write_script", status="failed")
        with original(
            job_id,
            now,
            reject_running_nodes=reject_running_nodes,
            revoke_reporting_nodes=revoke_reporting_nodes,
        ) as conn:
            yield conn

    monkeypatch.setattr(job_db, "lease_guarded_mutation", race)

    import pytest as _pytest

    with _pytest.raises(JobOperationError) as exc_info:
        rerun_service.rerun(workspace_id, job["id"], "publish_content")

    assert exc_info.value.reason_code == "upstream_failed"
    assert _node_statuses(job_db, job["id"])["publish_content"] == "pending"


def _node_statuses(job_db, job_id):
    return {n["node_key"]: n["status"] for n in job_db.list_job_nodes(job_id)}


def test_rerun_rejected_when_cross_branch_producer_failed(rerun_service, job_db):
    """#759 自审：stale 集内节点的隐式生产者若在重置集外且 failed，放行
    后调度的隐式生产者屏障会把 stale 节点永久阻塞——守卫必须拦住。"""
    from server.app.services.workflow_revisions import WorkflowRevisionService
    from server.app.workflows.definition import workflow_definition_from_dict

    definition = workflow_definition_from_dict(
        {
            "key": "wf759_xbranch",
            "label": "wf759_xbranch",
            "nodes": {
                "a": {"capability": "cap_a", "outputs": ["a.json"]},
                "b": {
                    "capability": "cap_b",
                    "after": ["a"],
                    "inputs": ["a.json", "p.json"],
                    "outputs": ["b.json"],
                },
                "p": {"capability": "cap_p", "outputs": ["p.json"]},
            },
            "edges": [],
        }
    )
    workspace = job_db.create_workspace("guard-xbranch")
    WorkflowRevisionService(job_db).ensure_active_revision(workspace["id"], definition)
    batch = job_db.create_run(
        "wf759_xbranch", "batch_by_ids", {"ids": ["1"]}, workspace_id=workspace["id"]
    )
    job = job_db.create_job(
        workflow_key="wf759_xbranch",
        source_type="question",
        source_id="1",
        run_id=batch["id"],
        title="xbranch",
        node_keys=["a", "b", "p"],
        workspace_id=workspace["id"],
    )
    job_db.update_job_node(job["id"], "p", status="failed")

    import pytest as _pytest

    with _pytest.raises(JobOperationError) as exc_info:
        rerun_service.rerun(workspace["id"], job["id"], "a")

    assert exc_info.value.reason_code == "upstream_failed"
