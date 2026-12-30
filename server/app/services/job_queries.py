from typing import Any

from server.app.db.rowmap import wire_batch_id
from server.app.jobs import JobQueries
from server.app.services import job_queries_node_memo as memo
from server.app.services.hydration_defer_projection import job_defer_views
from server.app.services.job_artifact_names import is_plausible_job_id
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_errors import InvalidOperationError, NotFoundError
from server.app.services.job_node_agent_projection import node_executor_projection
from server.app.services.job_node_ordering import ordered_job_nodes
from server.app.services.job_patch_query_summaries import summarize_paginated_jobs
from server.app.services.job_path_projection import resolve_record_paths
from server.app.services.job_query_presenters import (
    artifact_names,
    job_nodes_with_definition,
    node_summary,
)
from server.app.services.job_workflow_versions import is_workflow_outdated
from server.app.services.workflow_definitions import require_workspace_active_definition
from server.app.services.workflow_revision_format import definition_from_job_snapshot
from server.app.services.workspace_dag import build_workspace_dag
from server.app.services.workspace_execution_configuration import (
    WorkspaceExecutionConfigurationService,
)
from server.app.settings import Settings
from server.app.workflows.definition import WorkflowDefinition
from server.app.workflows.shared_resources import public_resource_pins

_RUN_PATH_FIELDS = {"log_path", "run_dir", "session_dir"}
_UNSET: Any = object()


class JobQueryService:
    def __init__(
        self,
        job_db: JobQueries,
        settings: Settings,
        workspace_execution_config: WorkspaceExecutionConfigurationService,
        object_store: JobArtifactObjectStore | None = None,
    ):
        self.job_db = job_db
        self.settings = settings
        self.workspace_execution_config = workspace_execution_config
        # D12: artifact listing is the local job_dir ∪ the object-storage
        # manifest (evicted cache entries stay listed). #279 step 1: the
        # param is typed as the artifact object store the call surface
        # actually reads (``enabled`` / ``names_for_job``), not Any — the
        # composition root (main.py) passes exactly this class.
        self.object_store = object_store

    def _job_or_404(self, job_id: str) -> dict[str, Any]:
        # #631 攻击复审 M1：控制字符 job_id（%00）会在 SQL 参数化时炸
        # psycopg DataError（500）；形状早拒（400）后再查库。
        if not is_plausible_job_id(job_id):
            raise InvalidOperationError("Invalid job id")
        job = self.job_db.get_job(job_id)
        if job is None:
            raise NotFoundError("Job not found")
        return job

    def _definition_for_job(self, job: dict[str, Any]) -> WorkflowDefinition:
        # Snapshot-less jobs fall back to their own workspace's active
        # revision (schema v50), never a global template.
        return definition_from_job_snapshot(job) or require_workspace_active_definition(
            self.job_db, str(job["workspace_id"]), str(job["workspace_id"])
        )

    def _artifact_names(self, job: dict[str, Any]) -> list[str]:
        names = set(artifact_names(job, self.settings))
        # enabled 门控：实例摘掉存储配置后清单里的名字读不到，不再列出。
        if self.object_store is not None and self.object_store.enabled:
            names |= self.object_store.names_for_job(str(job["id"]))
        return sorted(names)

    def _job_summary(
        self,
        job: dict[str, Any],
        nodes: list[dict[str, Any]],
        definition: WorkflowDefinition,
        active_revision: Any = _UNSET,
    ) -> dict[str, Any]:
        ordered_nodes = ordered_job_nodes(nodes, definition)
        summaries = [node_summary(node, definition) for node in ordered_nodes]
        memo.project_job_node_summaries(summaries, definition)
        completed_nodes = sum(1 for summary in summaries if summary["status"] == "completed")
        total_nodes = len(summaries)

        # 「当前节点」解析优先级与 scheduler summarize_job_status 对齐
        # （#1277）：running → failed → awaiting_approval → ready。
        # failed 保持既有优先——并行分支「一边 awaiting_approval、一边
        # failed」时 job 级状态是 failed，active 节点也指向失败节点；
        # awaiting_approval/ready 同属「执行面当前所在」——停在审批门或
        # 就绪待跑时当前节点是门/就绪节点本身，不能落到下游首个 pending。
        # 同优先级内的 tie-break 是 job_nodes.id（插入序，#1294），与
        # job_filtering._ACTIVE_NODE_CLAUSE / facet node_counts 共享同一
        # 语义：声明/插入序不保证等于拓扑序，而 SQL 侧无法复现拓扑位次
        # （边不在关系表里），故摘要侧向 id 序对齐，保证 ?active_node_key=
        # 过滤、facet 计数与列表行三者一致。
        active_node_key: str | None = None
        for active_status in ("running", "failed", "awaiting_approval", "ready"):
            candidates = [node for node in nodes if str(node["status"]) == active_status]
            if candidates:
                active_node_key = str(min(candidates, key=lambda node: node["id"])["node_key"])
                break

        error_summary = ""
        if active_node_key is not None:
            active_summary = next(
                (summary for summary in summaries if summary["node_key"] == active_node_key),
                None,
            )
            if active_summary is not None:
                error_summary = active_summary["error_message"][:240]

        if active_revision is _UNSET:
            active = self.job_db.get_active_workflow_revision(
                str(job["workspace_id"]), str(job["workspace_id"])
            )
        else:
            active = active_revision
        job_workflow_version = job.get("workflow_version")
        is_outdated = is_workflow_outdated(job, active)

        job = resolve_record_paths(job, self.settings.data_dir, {"storage_dir"})
        return {
            **job,
            # Wire compatibility: the API field keeps the legacy name while
            # the column is jobs.run_id (schema v53); the value is the run id.
            "batch_id": wire_batch_id(job),
            "labels": list(job.get("labels", [])),
            "label_details": list(job.get("label_details", [])),
            "workflow_revision_id": job.get("workflow_revision_id", ""),
            "workflow_version": job_workflow_version,
            "workflow_definition_hash": job.get("workflow_definition_hash", ""),
            "outcome": job.get("outcome", ""),
            "current_workflow_revision_id": str(active["id"]) if active else "",
            "current_workflow_revision_version": active["version"] if active else None,
            "is_workflow_outdated": is_outdated,
            "node_summaries": summaries,
            "completed_nodes": completed_nodes,
            "total_nodes": total_nodes,
            "active_node_key": active_node_key,
            "error_summary": error_summary,
            "execution_control": {
                "mode": job.get("execution_mode", "full"),
                "target_node_key": job.get("target_node_key"),
                "paused": bool(job.get("execution_paused", False)),
                "pause_reason": job.get("pause_reason", ""),
            },
        }

    def list_jobs(
        self,
        workspace_id: str,
        workflow_key: str | None = None,
        status: str | None = None,
        run_id: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        jobs = self.job_db.list_jobs(
            workspace_id=workspace_id,
            workflow_key=workflow_key,
            status=status,
            run_id=run_id,
            limit=limit,
        )
        return summarize_paginated_jobs(self, self.job_db, jobs)

    def detail(self, job_id: str) -> dict[str, Any]:
        job = self._job_or_404(job_id)
        labels, label_details = self.job_db.list_job_label_projection(
            str(job["workspace_id"]), [job_id]
        )
        job = {
            **job,
            "labels": labels.get(job_id, []),
            "label_details": label_details.get(job_id, []),
        }
        definition = self._definition_for_job(job)
        nodes = self.job_db.list_job_nodes(job_id)
        nodes_with_definition = job_nodes_with_definition(nodes, definition)
        memo.project_job_nodes(
            nodes_with_definition, definition, self.job_db.list_latest_job_node_memo_events(job_id)
        )
        executors = node_executor_projection(
            self.job_db, job_id, str(job["workspace_id"]), definition, nodes
        )
        # #887：hydration 悬挂行维持 defer 时，受阻等待节点带原因与建议重跑节点。
        defer_views = job_defer_views(self.job_db, job, definition, nodes)
        for node in nodes_with_definition:
            node["hydration_defer"] = defer_views.get(str(node["node_key"]))
            node.update(executors[str(node["node_key"])])
        return {
            "job": self._job_summary(job, nodes, definition),
            "nodes": nodes_with_definition,
            "runs": memo.project_node_runs(
                self.job_db.list_node_runs(job_id), self.settings.data_dir, _RUN_PATH_FIELDS
            ),
            "artifacts": self._artifact_names(job),
            "shared_resources": public_resource_pins(
                self.job_db.get_job_shared_resource_pins(job_id)
            ),
        }

    def workspace_runs(
        self,
        workspace_id: str,
        status: str | None = None,
        node_key: str | None = None,
        job_id: str | None = None,
        skill: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        # skill 透传（schema v75，#410 codex 四轮 P1）：latest 回显按绑定
        # key 过滤，避免换绑节点的旧 run 冒充新绑定的执行版本。
        runs = self.job_db.list_workspace_node_runs(
            workspace_id, status=status, node_key=node_key, job_id=job_id, skill=skill, limit=limit
        )
        return memo.project_node_runs(runs, self.settings.data_dir, _RUN_PATH_FIELDS)

    def workspace_dag(self, workspace_id: str) -> dict[str, Any]:
        return build_workspace_dag(self.job_db, workspace_id)
