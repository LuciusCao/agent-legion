from typing import Literal

from pydantic import BaseModel, Field

from server.app.routes.job_client_token_contracts import JobClientTokenFields
from server.app.routes.job_execution_control_contracts import ExecutionControlSummaryResponse
from server.app.routes.job_memo_view_contracts import NodeMemoEventResponse, NodeMemoReuseResponse
from server.app.routes.run_contracts import RunSharedResourceRecord


class JobNodeSummaryResponse(BaseModel):
    node_key: str
    label: str
    status: str
    error_message: str
    memoize: bool | None = None


class JobLabelDetailResponse(BaseModel):
    id: str
    name: str
    color: str


class JobSummaryResponse(JobClientTokenFields, BaseModel):
    id: str
    workspace_id: str
    source_type: str
    source_id: str
    batch_id: str
    title: str
    labels: list[str] = Field(default_factory=list)
    label_details: list[JobLabelDetailResponse] = Field(default_factory=list)
    status: str
    storage_dir: str
    error_message: str
    created_at: str
    updated_at: str
    workflow_revision_id: str = ""
    workflow_version: int | None = None
    workflow_definition_hash: str = ""
    outcome: str = ""
    current_workflow_revision_id: str = ""
    current_workflow_revision_version: int | None = None
    is_workflow_outdated: bool = False
    node_summaries: list[JobNodeSummaryResponse] = Field(default_factory=list)
    completed_nodes: int = 0
    total_nodes: int = 0
    active_node_key: str | None = None
    error_summary: str = ""
    packed: int = 0
    execution_control: ExecutionControlSummaryResponse = Field(
        default_factory=ExecutionControlSummaryResponse
    )


class JobsResponse(BaseModel):
    jobs: list[JobSummaryResponse]
    # #735 review P2-1：截断永不静默——limit 上限（默认 500、最大 2000）
    # 砍掉匹配集时必为 true；调用方拿 run 的 job_ids 或更高的显式 limit
    # 对账余量。
    truncated: bool


class HydrationDeferResponse(BaseModel):
    """#887：节点因输入恢复不全（悬挂清单行）被挡，而非普通排队。"""

    inputs: list[str]
    reasons: list[str] = Field(
        description="object_missing | hash_mismatch | corrupt（重试不会自愈的恢复失败）"
    )
    rerun_nodes: list[str] = Field(description="建议重跑以重新生成这些输入的生产节点 key")


class JobNodeResponse(BaseModel):
    id: int
    job_id: str
    node_key: str
    status: str
    stale_reason: str
    error_message: str
    started_at: str | None = None
    finished_at: str | None = None
    created_at: str
    label: str
    capability: str
    after: list[str]
    inputs: list[str]
    outputs: list[str]
    execution_type: Literal["code", "agent"] | None = None
    # fmt: off
    executor_id: str | None = Field(default=None, description="Deprecated: use execution_type.", json_schema_extra={"deprecated": True})
    # fmt: on
    # #731: retired executor vocabulary removed — the runtime projection only
    # ever produces "code" (implicit code pool) or None (agent nodes,
    # job_node_agent_projection); pi/openclaw retired with their runtimes (#75).
    # fmt: off
    executor_kind: Literal["code"] | None = Field(default=None, description="Deprecated: use execution_type.", json_schema_extra={"deprecated": True})
    # fmt: on
    agent_id: str | None = None
    worker_id: str | None = None
    # PR #1085: the shared route decision (same as dispatch) says this node
    # would fail as a configuration error (e.g. a route to an unpublished
    # Agent); execution_type, executor_kind and agent_id are then all None.
    route_error: str | None = None
    hydration_defer: HydrationDeferResponse | None = None
    memoize: bool | None = None
    memo_event: NodeMemoEventResponse | None = None


class NodeRunResponse(BaseModel):
    id: int
    job_id: str
    node_key: str
    status: str
    started_at: str
    finished_at: str | None = None
    command_json: str
    exit_code: int | None = None
    log_path: str
    error_message: str
    run_dir: str
    session_dir: str
    runner: str = ""
    # #410: the version the run actually executed (skill repo HEAD commit or
    # the frozen tag). Empty for runs that predate skill binding; surfaced so
    # the studio can echo the resolved version for `latest` bindings.
    skill_version: str = ""
    # #410 (schema v75): the dispatched skill key (manifest pin ``skill``).
    # skill_version is ``ref@commit12`` — its prefix is a ref, not the key, so
    # the studio latest-run echo filters runs by this column to avoid echoing
    # the previous binding's version after a rebind.
    skill: str = ""
    memo_reuse: NodeMemoReuseResponse | None = None


class LogEventResponse(BaseModel):
    type: str
    title: str
    detail: str
    truncated: bool


class JobLogResponse(BaseModel):
    run_id: int
    log: str
    truncated: bool
    structured: list[LogEventResponse] | None = None
    raw_url: str | None = None


class JobDetailResponse(BaseModel):
    job: JobSummaryResponse
    nodes: list[JobNodeResponse]
    runs: list[NodeRunResponse]
    artifacts: list[str]
    shared_resources: list[RunSharedResourceRecord] = Field(default_factory=list)
