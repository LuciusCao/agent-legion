from __future__ import annotations

from typing import Any, Literal, Self

from pydantic import BaseModel, Field, model_validator

from server.app.routes.job_batch_filter_contracts import JobFilterPayload
from server.app.routes.job_operation_contracts import JobMutationResultResponse


class JobRerunByFailureRequest(BaseModel):
    category: Literal["technical", "business", "unknown"]
    strategy: Literal["auto", "rerun_self", "rerun_upstream"] = "auto"
    # Optional explicit rerun start node: jobs whose matching failure is the
    # node itself or one of its downstream nodes rerun from this node instead
    # of the strategy-derived target; other selected jobs are skipped.
    from_node_key: str | None = None
    force_recompute: bool | None = Field(
        default=None, description="Optional; defaults to false when omitted or null."
    )
    # Empty job_ids + no filter selects every job with a matching failed run.
    job_ids: list[str] = Field(default_factory=list)
    filter: JobFilterPayload | None = None
    exclude_ids: list[str] = Field(default_factory=list)

    def rerun_options(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "strategy": self.strategy,
            "from_node_key": self.from_node_key,
            "force_recompute": self.force_recompute is True,
        }

    @model_validator(mode="after")
    def check_job_selection(self) -> Self:
        if self.filter is not None and self.job_ids:
            raise ValueError("job_ids and filter are mutually exclusive")
        return self


class JobRerunByFailureResultResponse(JobMutationResultResponse):
    # rerun_nodes 是本端点的「实际重跑节点 key 列表」（父类不再携带该
    # 字段——upgrade 统计改用 kept_node_count / rerun_node_count，issue
    # #645 review P2）。list[str] 保持 OpenAPI string[] 与 Pydantic 校验。
    rerun_nodes: list[str] = Field(default_factory=list)


class JobRerunByFailureResponse(BaseModel):
    results: list[JobRerunByFailureResultResponse]
