# 后端架构

## Overview

Agent Legion 后端基于 FastAPI，提供 REST API、SSE 事件推送和 WebSocket Agent 状态。核心职责包括：

- Agent Legion DAG 工作流执行（Workspace / Job / Node）
- 实例级外部服务连接（endpoint/凭据注入节点 dispatch）
- PostgreSQL 持久化与本地文件系统管理

## Directory Structure

```
server/app/
├── main.py                 # FastAPI 应用工厂 + 生命周期
├── routes/                 # REST API 路由
│   ├── agent_workers.py    # Agent Worker 注册、心跳、任务领取
│   ├── agents.py           # Agent 状态查询 (WebSocket)
│   ├── artifacts.py        # Agent Worker artifact 上传/下载
│   ├── common.py           # 健康检查等公共端点
│   ├── dashboard_events.py # Dashboard SSE 事件推送
│   ├── job_*.py            # Job 相关路由与合约
│   ├── jobs.py             # Agent Legion Job API
│   ├── packages.py         # 打包管理
│   ├── skill_catalog_route.py # Skill 目录查询
│   ├── token_usage.py      # Token 用量统计
│   ├── worker.py           # Worker 控制（暂停/恢复）
│   ├── workflow_*.py       # 工作流修订、草稿对比与节点代码发布
│   ├── workspace_*.py      # Workspace、执行配置、设置、密钥、共享材料
│   └── __init__.py         # 路由组装
├── services/               # 业务逻辑服务层
│   ├── job_*.py            # Job 查询、执行、重跑、删除、打包
│   ├── token_usage*.py     # Token 用量统计与定价
│   ├── workflow_*.py       # 工作流草稿、修订、格式转换
│   ├── workspace_*.py      # Workspace 配置与执行配置
│   └── ...
├── workflows/              # Agent Legion DAG 定义与执行
│   ├── definition.py       # 工作流定义解析
│   ├── scheduler.py        # DAG 调度
│   ├── workflow_node_execution.py # 节点执行
│   ├── skills.py           # Skill 路径解析 / 契约检查
│   └── ...
├── db/                     # 数据库层
│   └── schema.py           # 表结构定义
├── jobs/                   # Job 领域查询与类型
│   └── queries/            # JobQueries（含 WorkspaceQueriesMixin）等
├── agent_control/          # Agent Worker 控制面（issue #191 归包）：registry.py
│                         # 注册/鉴权/liveness、register_tokens*.py scoped token
│                         # 生命周期、completion.py 执行结果提交、
│                         # declarations.py 声明归一化
├── agent_broker/           # Agent 执行请求面：dispatch/enqueue/claim*.py claim 事务、
│                         # heartbeat_single / heartbeat_batch（#352 协议 v5）、
│                         # worker_events.py 结构化事件日志（#490）、
│                         # sweepers.py 租约回收、code_dispatch/code_manifest 分片派发
├── agent_catalog/          # Agent 定义目录：definition.py AgentDefinition 模型、
│                         # builtin.py legacy demo 模板（仅测试夹具/历史兼容；生产 seed 不调用）
├── agent_runtime/          # Host 侧 runtime catalog（AGENT_RUNTIMES）与各 runtime adapter
├── auth/                   # 用户鉴权：会话、scoped token、workspace 访问判定
├── bootstrap/              # 组装根的分域装配组（main.py 调用）
├── mcp_server/             # Studio agent MCP server（scoped token 下的创作工具面）
├── studio_chat/            # Studio chat 后端（ACP client 会话面）
├── storage/                # 实例对象存储：S3 设置与客户端
├── skills/                 # skill root 解析、版本锁与执行副本物化
├── configuration/          # 配置加载与 owned-keys 校验；executor_runtime.py
│                         # executor_runtime 配置模型（issue #188 中立化）
├── executors/              # Code executor、租赁调度与 capacity 控制
├── events/                 # 事件总线、Agent 发现与状态跟踪（agents.py）、WS 广播
├── workflow_worker/      # DAG workflow worker：thread.py 线程、ready.py 每 pass
│                         # 一次的 ready 候选收集、schedule.py lease 认领与提交、
│                         # agent_stock.py 产能库存配置
```

平台只携带无业务色彩的通用协议实现：实例级外部服务连接内置
`static_bearer` 与 `hmac_token`（通用 HMAC 签名换 token）adapter
（`server/app/services/connection_adapters.py` / `connection_adapter_hmac.py`），
具体业务系统的专属鉴权协议由业务侧以自定义节点代码承载。

## Data Flow

```
客户端请求 → FastAPI Router → Service Layer → DB / Executors
                     ↓
         SSE Events / WebSocket ← DB Notifications
                     ↓
               前端实时更新
```

`WorkflowWorkerThread` 定期轮询数据库，驱动 Agent Legion DAG Job 从 `queued` 向 `completed` 状态推进；Agent 路由节点经 `AgentExecutionBroker` 派发到 Worker，其余路由节点进入本地隐含 code 池执行。

## Key Decisions

- PostgreSQL 是唯一运行时数据库，通过连接池支撑多进程、多设备并发协调。连接获取全部共享 `pool_for(dsn)` 池（`read_connection` / `write_transaction` / `connect_database` 与 JobQueries 门面的 `read`/`write`/`connect`），池容可配到 1、checkout 超时 10s，因此**禁止嵌套池 checkout**（持连接块内再自开连接；#1239 族）：拆分先后两次 checkout 或 conn-first 骑调用方连接（#1226 契约）。机器防回归：`scripts/architecture/nested_pool_checkout.py`（DB-POOL-CHECKOUT-001，#1308），已知实例钉在 `config/architecture/nested-pool-checkout-allowlist.json`。
- Agent Legion DAG 是唯一的执行模型；workflow 是 workspace 内部的一份 DAG（schema v50 退役全局 catalog）。schema v62 起 workspace id 即 workflow key（创建时显式提供、终身不可变），创建路径不再种子示例模板——示例 workflow（`education_video_problems_generation`）仅经 `make import-demo` 提供 demo workspace，业务 workflow 经 workspace revision 发布 + 自定义节点发布承载。
- 所有文件 I/O 限制在 `data/` 目录内，由 `security.py` 做路径校验。
- 路由、服务、执行器之间有明确的边界：Route 只做 HTTP 适配，Service 处理业务逻辑，Executor 通过租赁（lease）申请容量。详见 [AGENTS.md](../../AGENTS.md)。
- 外部服务凭据与端点配置走实例级外部服务连接（admin 全局设置「外部服务连接」），见下文 Configuration Reference。
- CORS 来源由 env `AGENT_LEGION_CORS_ALLOW_ORIGINS` / `AGENT_LEGION_CORS_ALLOW_CREDENTIALS` 显式配置；默认仅允许本机 Vite 开发源。

## API Surface / Interface

<!-- AUTO-GENERATED: scripts/generate_architecture.py -->

### REST API 路由

> 所有路由挂载在 `/api` 前缀下。

| 方法 | 路径 | 处理函数 | 文件 |
|------|------|----------|------|
| GET | `/agent-definitions` | `list_agent_definitions` | routes/agent_definitions.py |
| GET | `/agent-definitions/{agent_id}` | `get_agent_definition` | routes/agent_definitions.py |
| GET | `/agent-definitions/{agent_id}/versions` | `list_agent_definition_versions` | routes/agent_definitions.py |
| POST | `/agent-register-tokens` | `create_register_token` | routes/agent_register_tokens.py |
| GET | `/agent-register-tokens` | `list_register_tokens` | routes/agent_register_tokens.py |
| DELETE | `/agent-register-tokens/{token_id}` | `delete_register_token` | routes/agent_register_tokens.py |
| GET | `/agent-runtimes` | `get_agent_runtimes` | routes/agent_runtimes.py |
| POST | `/agent-executions/claim` | `claim` | routes/agent_worker_claims.py |
| POST | `/agent-executions/{execution_id}/heartbeat` | `heartbeat` | routes/agent_worker_heartbeat.py |
| POST | `/agent-executions/heartbeats` | `heartbeat_batch` | routes/agent_worker_heartbeat_batch.py |
| GET | `/agent-workers/self/metrics` | `get_worker_metrics` | routes/agent_worker_metrics.py |
| POST | `/agent-workers/self/presence` | `report_presence` | routes/agent_worker_presence.py |
| POST | `/agent-workers/register` | `register` | routes/agent_workers.py |
| GET | `/agent-workers/self` | `get_worker_self` | routes/agent_workers.py |
| DELETE | `/agent-workers/{worker_id}` | `delete_worker` | routes/agent_workers.py |
| GET | `/agent-workers/console` | `worker_console` | routes/agent_workers.py |
| GET | `/agent-workers` | `list_workers` | routes/agent_workers.py |
| GET | `/agent-executions/{execution_id}/bundle` | `bundle` | routes/agent_workers.py |
| POST | `/agent-executions/{execution_id}/release-slot` | `release_slot` | routes/agent_workers.py |
| POST | `/agent-executions/{execution_id}/result` | `result` | routes/agent_workers.py |
| GET | `/agents` | `list_agents` | routes/agents.py |
| WEBSOCKET | `/agents` | `agents_ws` | routes/agents.py |
| POST | `/artifacts` | `upload_artifact` | routes/artifacts.py |
| GET | `/artifacts/{hash}` | `download_artifact` | routes/artifacts.py |
| GET | `/health` | `health` | routes/common.py |
| GET | `/admin/connections` | `list_connections` | routes/connections.py |
| GET | `/connections/keys` | `list_connection_keys` | routes/connections.py |
| GET | `/admin/connection-types` | `list_connection_types` | routes/connections.py |
| POST | `/admin/connections` | `create_connection` | routes/connections.py |
| PUT | `/admin/connections/{key}` | `update_connection` | routes/connections.py |
| DELETE | `/admin/connections/{key}` | `delete_connection` | routes/connections.py |
| POST | `/admin/connections/{key}/test` | `test_connection` | routes/connections.py |
| GET | `/dashboard/events` | `dashboard_events` | routes/dashboard_events.py |
| GET | `/workspaces/{workspace_id}/jobs/{job_id}` | `get_external_job_status` | routes/external_artifacts.py |
| GET | `/workspaces/{workspace_id}/jobs/{job_id}/artifacts` | `list_external_artifacts` | routes/external_artifacts.py |
| GET | `/workspaces/{workspace_id}/jobs/{job_id}/artifacts/{artifact_name:path}/raw` | `get_external_artifact_raw` | routes/external_artifacts.py |
| GET | `/workspaces/{workspace_id}/failed-node-runs` | `list_failed_node_runs` | routes/failed_node_runs.py |
| POST | `/workspaces/{workspace_id}/jobs/rerun-by-failure` | `rerun_jobs_by_failure_category` | routes/failed_node_runs.py |
| GET | `/admin/infra-connections` | `get_infra_connections` | routes/infra_connections.py |
| POST | `/admin/infra-connections/test` | `test_infra_connection` | routes/infra_connections.py |
| GET | `/admin/instance-settings` | `get_instance_settings` | routes/instance_settings.py |
| PUT | `/admin/instance-settings` | `put_instance_settings` | routes/instance_settings.py |
| POST | `/workspaces/{workspace_id}/jobs/{job_id}/nodes/{node_key}/approval` | `decide_approval` | routes/job_approvals.py |
| GET | `/workspaces/{workspace_id}/jobs/{job_id}/approvals` | `list_approval_decisions` | routes/job_approvals.py |
| GET | `/jobs/{job_id}/artifacts/{artifact_name}/raw` | `get_artifact_raw` | routes/job_artifact_raw.py |
| GET | `/jobs/{job_id}/raw-artifacts/{artifact_name:path}` | `get_artifact_raw_nested` | routes/job_artifact_raw_nested.py |
| GET | `/jobs/{job_id}/artifacts/{artifact_name:path}` | `get_artifact` | routes/job_artifacts.py |
| GET | `/jobs/{job_id}/runs/{run_id}/log` | `get_job_run_log` | routes/job_artifacts.py |
| POST | `/workspaces/{workspace_id}/jobs/batch-approve` | `batch_approve` | routes/job_batch_approval.py |
| POST | `/workspaces/{workspace_id}/jobs/batch-reject` | `batch_reject` | routes/job_batch_approval.py |
| GET | `/workspaces/{workspace_id}/job-batch-operations/{op_id}` | `get_job_batch_operation` | routes/job_batch_operations.py |
| GET | `/workspaces/{workspace_id}/job-batch-operations/{op_id}/results` | `list_job_batch_operation_results` | routes/job_batch_operations.py |
| POST | `/workspaces/{workspace_id}/job-batch-operations/{op_id}/pause` | `pause_batch_operation` | routes/job_batch_operations_control.py |
| POST | `/workspaces/{workspace_id}/job-batch-operations/{op_id}/resume` | `resume_batch_operation` | routes/job_batch_operations_control.py |
| POST | `/workspaces/{workspace_id}/job-batch-operations/{op_id}/cancel` | `cancel_batch_operation` | routes/job_batch_operations_control.py |
| GET | `/workspaces/{workspace_id}/job-batch-operations` | `list_job_batch_operations` | routes/job_batch_operations_listing.py |
| POST | `/workspaces/{workspace_id}/job-batch-operations/{op_id}/archive` | `archive_job_batch_operation` | routes/job_batch_operations_listing.py |
| POST | `/workspaces/{workspace_id}/job-batch-operations/{op_id}/retry-failed` | `retry_failed_batch_operation` | routes/job_batch_operations_retry.py |
| POST | `/workspaces/{workspace_id}/job-batches` | `create_workspace_job_batch` | routes/job_batches.py |
| GET | `/jobs/{job_id}/{invalid_path:path}` | `reject_invalid_job_subpath` | routes/job_invalid_paths.py |
| GET | `/workspaces/{workspace_id}/job-labels` | `list_job_labels` | routes/job_label_catalog.py |
| POST | `/workspaces/{workspace_id}/job-labels` | `create_job_label` | routes/job_label_catalog.py |
| PATCH | `/workspaces/{workspace_id}/job-labels/{label_id}` | `patch_job_label` | routes/job_label_catalog.py |
| DELETE | `/workspaces/{workspace_id}/job-labels/{label_id}` | `delete_job_label` | routes/job_label_catalog.py |
| DELETE | `/workspaces/{workspace_id}/jobs/{job_id}/labels/{label_id}` | `delete_job_label_association` | routes/job_label_catalog.py |
| POST | `/workspaces/{workspace_id}/jobs/batch-add-label` | `batch_add_job_label` | routes/job_labels.py |
| GET | `/workspaces/{workspace_id}/jobs/snapshot` | `snapshot_workspace_jobs` | routes/job_list.py |
| GET | `/workspaces/{workspace_id}/jobs/facets` | `workspace_job_facets` | routes/job_list.py |
| POST | `/workspaces/{workspace_id}/jobs/batch-rerun` | `batch_rerun_workspace_jobs` | routes/job_mutations.py |
| DELETE | `/workspaces/{workspace_id}/jobs/batch` | `batch_delete_workspace_jobs` | routes/job_mutations.py |
| POST | `/jobs/{job_id}/nodes/{node_key}/rerun` | `rerun_node` | routes/job_mutations.py |
| DELETE | `/jobs/{job_id}` | `delete_job` | routes/job_mutations.py |
| POST | `/jobs/{job_id}/run-to` | `run_to` | routes/job_mutations.py |
| POST | `/jobs/{job_id}/continue` | `continue_job` | routes/job_mutations.py |
| POST | `/workspaces/{workspace_id}/jobs/batch-run-to` | `batch_run_to` | routes/job_mutations.py |
| POST | `/workspaces/{workspace_id}/jobs/batch-pause` | `batch_pause_workspace_jobs` | routes/job_pause_batch.py |
| POST | `/workspaces/{workspace_id}/jobs/batch-resume` | `batch_resume_workspace_jobs` | routes/job_pause_batch.py |
| POST | `/workspaces/{workspace_id}/jobs/batch-rerun/preview` | `preview_batch_rerun_workspace_jobs` | routes/job_rerun_preview.py |
| POST | `/workspaces/{workspace_id}/events/stress` | `record_stress_events` | routes/job_stress_events.py |
| POST | `/jobs/{job_id}/upgrade-workflow` | `upgrade_job_workflow` | routes/job_workflow_upgrade.py |
| POST | `/workspaces/{workspace_id}/jobs/batch-upgrade-workflow` | `batch_upgrade_jobs_workflow` | routes/job_workflow_upgrade_batch.py |
| GET | `/workspaces/{workspace_id}/jobs` | `list_workspace_jobs` | routes/jobs.py |
| GET | `/jobs/{job_id}` | `get_job` | routes/jobs.py |
| POST | `/workspaces/{workspace_id}/material-bundles` | `create_bundle` | routes/material_bundles.py |
| GET | `/workspaces/{workspace_id}/material-bundles` | `list_bundles` | routes/material_bundles.py |
| GET | `/workspaces/{workspace_id}/material-bundles/{bundle_id}` | `get_bundle` | routes/material_bundles.py |
| DELETE | `/workspaces/{workspace_id}/material-bundles/{bundle_id}` | `delete_bundle` | routes/material_bundles.py |
| POST | `/workspaces/{workspace_id}/materials/presign` | `presign_material` | routes/materials.py |
| POST | `/workspaces/{workspace_id}/materials/{material_id}/complete` | `complete_material` | routes/materials.py |
| GET | `/workspaces/{workspace_id}/materials` | `list_materials` | routes/materials.py |
| GET | `/workspaces/{workspace_id}/materials/{material_id}` | `get_material` | routes/materials.py |
| DELETE | `/workspaces/{workspace_id}/materials/{material_id}` | `delete_material` | routes/materials.py |
| GET | `/metrics/overview` | `get_metrics_overview` | routes/metrics.py |
| GET | `/ops/storage` | `get_ops_storage` | routes/ops_storage.py |
| POST | `/workspaces/{workspace_id}/jobs/clear-packed` | `clear_workspace_jobs_packed_status` | routes/package_clear_packed.py |
| POST | `/workspaces/{workspace_id}/packages/{package_id:int}/share-targets/{target_workspace_id}/delete-operations` | `create_package_share_target_delete_operation` | routes/package_physical_lifecycle.py |
| GET | `/workspaces/{workspace_id}/packages/{package_id:int}/share-target-operations/{operation_id}/physical` | `get_package_share_target_delete_operation` | routes/package_physical_lifecycle.py |
| GET | `/workspaces/{workspace_id}/packages/{package_id:int}/share-targets` | `list_package_share_targets` | routes/package_share_lifecycle.py |
| POST | `/workspaces/{workspace_id}/packages/{package_id:int}/share-targets/{target_workspace_id}/revoke-operations` | `create_package_share_revoke_operation` | routes/package_share_lifecycle.py |
| GET | `/workspaces/{workspace_id}/packages/{package_id:int}/share-target-operations/{operation_id}` | `get_package_share_lifecycle_operation` | routes/package_share_lifecycle.py |
| POST | `/workspaces/{workspace_id}/packages/{package_id:int}/share-target-operations/{operation_id}/confirm` | `confirm_package_share_revoke_operation` | routes/package_share_lifecycle.py |
| POST | `/workspaces/{workspace_id}/packages/{package_id:int}/shares` | `share_package` | routes/package_shares.py |
| GET | `/workspaces/{workspace_id}/packages/{package_id:int}/shares/{share_id}` | `get_package_share` | routes/package_shares.py |
| GET | `/workspaces/{workspace_id}/materials/{material_id}/package-share-provenance` | `get_material_package_share_provenance` | routes/package_shares.py |
| DELETE | `/workspaces/{workspace_id}/packages/{package_id:int}` | `delete_workspace_package_route` | routes/package_source_lifecycle.py |
| GET | `/workspaces/{workspace_id}/packages/{package_id:int}/lifecycle-operations/{operation_id}` | `get_package_lifecycle_operation_route` | routes/package_source_lifecycle.py |
| GET | `/workspaces/{workspace_id}/packages` | `list_workspace_packages` | routes/packages.py |
| PATCH | `/workspaces/{workspace_id}/packages/{package_id:int}` | `update_workspace_package_route` | routes/packages.py |
| GET | `/workspaces/{workspace_id}/packages/{filename:path}` | `download_workspace_package` | routes/packages.py |
| GET | `/workspaces/{workspace_id}/preview-panel/published` | `get_published` | routes/preview_panels.py |
| GET | `/workspaces/{workspace_id}/preview-panel` | `get_state` | routes/preview_panels.py |
| POST | `/workspaces/{workspace_id}/preview-panel/publish` | `publish` | routes/preview_panels.py |
| POST | `/workspaces/{workspace_id}/preview-panel/archive` | `archive` | routes/preview_panels.py |
| POST | `/workspaces/{workspace_id}/quality/sample-batches` | `create_sample_batch` | routes/quality.py |
| GET | `/workspaces/{workspace_id}/quality/sample-batches` | `list_sample_batches` | routes/quality.py |
| GET | `/workspaces/{workspace_id}/quality/sample-batches/{batch_id}` | `get_sample_batch` | routes/quality.py |
| GET | `/workspaces/{workspace_id}/quality/sample-batches/{batch_id}/stats` | `get_sample_batch_stats` | routes/quality.py |
| GET | `/workspaces/{workspace_id}/quality/sample-items/{item_id}` | `get_sample_item` | routes/quality.py |
| POST | `/workspaces/{workspace_id}/quality/sample-items/{item_id}/labels` | `add_sample_item_label` | routes/quality.py |
| POST | `/workspaces/{workspace_id}/quality/sample-items/{item_id}/replays` | `create_replay` | routes/quality_replays.py |
| GET | `/workspaces/{workspace_id}/quality/sample-items/{item_id}/replay-profiles` | `list_replay_profiles` | routes/quality_replays.py |
| GET | `/workspaces/{workspace_id}/quality/sample-items/{item_id}/replays` | `list_replays` | routes/quality_replays.py |
| GET | `/workspaces/{workspace_id}/quality/replays/{replay_id}` | `get_replay` | routes/quality_replays.py |
| GET | `/workspaces/{workspace_id}/packages/{package_id:int}` | `get_workspace_package` | routes/release_packages.py |
| GET | `/workspaces/{workspace_id}/packages/{package_id:int}/jobs` | `list_release_package_jobs` | routes/release_packages.py |
| GET | `/workspaces/{workspace_id}/packages/{package_id:int}/items` | `list_release_package_items` | routes/release_packages.py |
| GET | `/workspaces/{workspace_id}/packages/{package_id:int}/download` | `download_release_package` | routes/release_packages.py |
| POST | `/workspaces/{workspace_id}/packages/{package_id:int}/retry` | `retry_workspace_package` | routes/release_packages.py |
| POST | `/workspaces/{workspace_id}/jobs/package` | `package_workspace_jobs` | routes/release_packages.py |
| GET | `/workspaces/{workspace_id}/run-batches` | `list_run_batches` | routes/run_batches.py |
| POST | `/workspaces/{workspace_id}/run-batches/{run_id}/archive` | `archive_run_batch` | routes/run_batches.py |
| GET | `/workspaces/{workspace_id}/runs/{run_id}/items` | `preview_run_expansion_items` | routes/run_expansion.py |
| GET | `/workspaces/{workspace_id}/jobs/{job_id}/input-sources` | `get_job_input_sources` | routes/run_expansion.py |
| GET | `/workspaces/{workspace_id}/run-expansion` | `get_run_expansion_runtime` | routes/run_expansion.py |
| GET | `/workspaces/{workspace_id}/shared-resource-run-confirmation` | `get_run_confirmation` | routes/run_shared_resources.py |
| POST | `/workspaces/{workspace_id}/runs` | `create_run` | routes/runs.py |
| GET | `/workspaces/{workspace_id}/runs` | `list_runs` | routes/runs.py |
| GET | `/workspaces/{workspace_id}/runs/{run_id}` | `get_run` | routes/runs.py |
| GET | `/metrics/runtime-profile` | `get_runtime_profile` | routes/runtime_profile.py |
| POST | `/workspaces/{workspace_id}/shared-resources` | `create_resource` | routes/shared_resources.py |
| GET | `/workspaces/{workspace_id}/shared-resources` | `list_resources` | routes/shared_resources.py |
| GET | `/workspaces/{workspace_id}/shared-resources/{resource_id}` | `get_resource` | routes/shared_resources.py |
| POST | `/workspaces/{workspace_id}/shared-resources/{resource_id}/versions` | `create_version` | routes/shared_resources.py |
| GET | `/workspaces/{workspace_id}/shared-resources/{resource_id}/versions` | `list_versions` | routes/shared_resources.py |
| GET | `/workspaces/{workspace_id}/shared-resources/{resource_id}/versions/{version}` | `get_version` | routes/shared_resources.py |
| PUT | `/workspaces/{workspace_id}/shared-resources/{resource_id}/selection` | `select_version` | routes/shared_resources.py |
| GET | `/workspaces/{workspace_id}/shared-resources/{resource_id}/shares` | `list_grants` | routes/shared_resources.py |
| DELETE | `/workspaces/{workspace_id}/shared-resources/{resource_id}/shares/{target_workspace_id}` | `revoke_share` | routes/shared_resources.py |
| DELETE | `/workspaces/{workspace_id}/shared-resources/{resource_id}/versions/{version}` | `delete_version` | routes/shared_resources.py |
| POST | `/workspaces/{workspace_id}/shared-resources/{resource_id}/shares` | `share_resource` | routes/shared_resources.py |
| GET | `/agent-catalog/skills/{skill_key:path}` | `get_skill` | routes/skill_catalog_route.py |
| GET | `/skills/directories` | `list_skill_directories` | routes/skill_directories.py |
| POST | `/skills/validate` | `validate_skill` | routes/skills.py |
| GET | `/skills/tags` | `list_skill_tags` | routes/skills.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/release-manifest` | `get_target_release_manifest` | routes/studio_agent_action_requests.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/release-manifest/revisions` | `list_target_release_manifest_revisions` | routes/studio_agent_action_requests.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/packages` | `list_target_release_packages` | routes/studio_agent_action_requests.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/packages/{package_id:int}` | `get_target_release_package` | routes/studio_agent_action_requests.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/packages/{package_id:int}/jobs` | `list_target_release_package_jobs` | routes/studio_agent_action_requests.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/packages/{package_id:int}/items` | `list_target_release_package_items` | routes/studio_agent_action_requests.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/runs/{run_id}/items` | `preview_target_run_expansion` | routes/studio_agent_action_requests.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/jobs/{job_id}/input-sources` | `get_target_job_input_sources` | routes/studio_agent_action_requests.py |
| POST | `/studio-agent/tools/target-workspaces/{target_workspace_id}/action-requests` | `create_target_action_request` | routes/studio_agent_action_requests.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/action-requests/{request_id}` | `get_target_action_request` | routes/studio_agent_action_requests.py |
| POST | `/studio-agent/action-requests/{request_id}/confirm` | `confirm_action_request` | routes/studio_agent_action_requests.py |
| POST | `/studio-agent/action-requests/{request_id}/cancel` | `cancel_action_request` | routes/studio_agent_action_requests.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/workflow/draft` | `get_target_workflow_draft` | routes/studio_agent_authoring_reads.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/skills-shared` | `get_target_shared_materials` | routes/studio_agent_authoring_reads.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/agent-definitions` | `list_agent_definitions` | routes/studio_agent_catalog_read_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/runtime-models` | `get_runtime_models` | routes/studio_agent_catalog_read_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/agent-runtimes` | `get_agent_runtimes` | routes/studio_agent_catalog_read_tools.py |
| GET | `/studio-agent/tools/chat-sessions/{session_id}/context` | `get_chat_session_context` | routes/studio_agent_context.py |
| GET | `/studio-agent/tools/accessible-workspaces` | `list_accessible_workspaces` | routes/studio_agent_cross_workspace_tools.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/workflow/active` | `get_target_active_workflow` | routes/studio_agent_cross_workspace_tools.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/skills/{skill_key:path}` | `get_target_skill` | routes/studio_agent_cross_workspace_tools.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/nodes/{node_key}/code` | `get_target_node_code` | routes/studio_agent_cross_workspace_tools.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/jobs` | `list_target_jobs` | routes/studio_agent_cross_workspace_tools.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/jobs/compare` | `compare_target_jobs` | routes/studio_agent_cross_workspace_tools.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/jobs/{job_id}` | `get_target_job_detail` | routes/studio_agent_cross_workspace_tools.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/jobs/{job_id}/logs` | `get_target_node_logs` | routes/studio_agent_cross_workspace_tools.py |
| GET | `/studio-agent/tools/target-workspaces/{target_workspace_id}/jobs/{job_id}/artifacts/{artifact_name:path}` | `read_target_artifact` | routes/studio_agent_cross_workspace_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/workflow/draft` | `get_workflow_draft_route` | routes/studio_agent_draft_tools.py |
| PUT | `/studio-agent/tools/workspaces/{workspace_id}/workflow/draft` | `save_workflow_draft_route` | routes/studio_agent_draft_tools.py |
| GET | `/studio-agent/tools/chat-sessions/{session_id}/job-context` | `get_job_context` | routes/studio_agent_job_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/jobs` | `list_jobs` | routes/studio_agent_job_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/jobs/compare` | `compare_jobs` | routes/studio_agent_job_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/jobs/{job_id}` | `get_job_detail` | routes/studio_agent_job_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/jobs/{job_id}/logs` | `get_node_logs` | routes/studio_agent_job_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/jobs/{job_id}/artifacts/{artifact_name}` | `read_artifact` | routes/studio_agent_job_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/preview/context` | `preview_context` | routes/studio_agent_preview_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/preview/panel` | `get_preview_panel` | routes/studio_agent_preview_tools.py |
| PUT | `/studio-agent/tools/workspaces/{workspace_id}/preview/panel/draft` | `save_preview_panel_draft` | routes/studio_agent_preview_tools.py |
| POST | `/studio-agent/tools/workspaces/{workspace_id}/node-prompt` | `get_node_prompt` | routes/studio_agent_prompt_tools.py |
| PUT | `/studio-agent/tools/workspaces/{workspace_id}/node-prompt` | `save_node_prompt_route` | routes/studio_agent_prompt_tools.py |
| POST | `/studio-agent/tools/workspaces/{workspace_id}/workflow/publish-request` | `request_workflow_publish` | routes/studio_agent_publish_tools.py |
| GET | `/studio-agent/tools/publish-requests/{request_id}` | `get_publish_request_status` | routes/studio_agent_publish_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/skills-shared` | `get_shared_materials` | routes/studio_agent_shared_tools.py |
| PUT | `/studio-agent/tools/workspaces/{workspace_id}/skills-shared` | `save_shared_materials` | routes/studio_agent_shared_tools.py |
| POST | `/studio-agent/tools/workspaces/{workspace_id}/skills-shared/propagate` | `propagate_shared_materials_endpoint` | routes/studio_agent_shared_tools.py |
| POST | `/studio-agent/tools/workspaces/{workspace_id}/skills` | `create_skill` | routes/studio_agent_skill_creation_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/skills/{skill_key:path}` | `get_skill` | routes/studio_agent_skill_tools.py |
| POST | `/studio-agent/tools/workspaces/{workspace_id}/skills/{skill_key:path}/validate` | `validate_skill` | routes/studio_agent_skill_tools.py |
| POST | `/studio-agent/tools/workspaces/{workspace_id}/skills/{skill_key:path}/versions` | `save_skill_version` | routes/studio_agent_skill_tools.py |
| POST | `/studio-agent-tokens` | `mint_token` | routes/studio_agent_tokens.py |
| GET | `/studio-agent-tokens` | `list_tokens` | routes/studio_agent_tokens.py |
| DELETE | `/studio-agent-tokens/{token_id}` | `revoke_token` | routes/studio_agent_tokens.py |
| POST | `/studio-agent/tools/workspaces/{workspace_id}/workflow/validate` | `validate_workflow` | routes/studio_agent_tools.py |
| POST | `/studio-agent/tools/workspaces/{workspace_id}/workflow/compare` | `compare_workflow` | routes/studio_agent_tools.py |
| PUT | `/studio-agent/tools/workspaces/{workspace_id}/nodes/{node_key}/code/draft` | `save_node_code_draft` | routes/studio_agent_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/workflow/active` | `get_active_revision` | routes/studio_agent_tools.py |
| GET | `/studio-agent/tools/workspaces/{workspace_id}/nodes/{node_key}/code` | `get_node_code_state` | routes/studio_agent_tools.py |
| GET | `/admin/studio-agents` | `get_studio_agents` | routes/studio_agents_admin.py |
| PUT | `/admin/studio-agents` | `put_studio_agents` | routes/studio_agents_admin.py |
| POST | `/admin/studio-agents/redetect` | `redetect_studio_agents` | routes/studio_agents_admin.py |
| GET | `/workspaces/{workspace_id}/studio-chat/agents` | `list_agents` | routes/studio_chat.py |
| POST | `/workspaces/{workspace_id}/studio-chat/sessions` | `create_session` | routes/studio_chat.py |
| DELETE | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}` | `close_session` | routes/studio_chat.py |
| POST | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/resume` | `resume_session` | routes/studio_chat.py |
| POST | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/messages` | `send_message` | routes/studio_chat.py |
| POST | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/cancel` | `cancel_turn` | routes/studio_chat.py |
| POST | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/permissions/{request_id}` | `answer_permission` | routes/studio_chat.py |
| GET | `/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/workflow/draft` | `read_target_workflow_draft` | routes/studio_chat_authoring.py |
| GET | `/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/nodes/{node_key}/code` | `read_target_node_code` | routes/studio_chat_authoring.py |
| GET | `/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/skills/{skill_key:path}` | `read_target_skill` | routes/studio_chat_authoring.py |
| GET | `/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/action-requests/{request_id}/skill-version-preview` | `preview_target_skill_version` | routes/studio_chat_authoring.py |
| GET | `/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/skills-shared` | `read_target_shared_materials` | routes/studio_chat_authoring.py |
| POST | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/permissions/allow-all` | `set_allow_all` | routes/studio_chat_config.py |
| POST | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/mode` | `set_mode` | routes/studio_chat_config.py |
| POST | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/config-options` | `set_config_option` | routes/studio_chat_config.py |
| PUT | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/context` | `update_context` | routes/studio_chat_context.py |
| GET | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/events` | `session_events` | routes/studio_chat_events.py |
| POST | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/home` | `switch_home` | routes/studio_chat_home.py |
| GET | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/messages/{message_id}` | `get_message` | routes/studio_chat_message_read.py |
| GET | `/workspaces/{workspace_id}/studio-chat/sessions` | `list_sessions` | routes/studio_chat_session_list.py |
| PATCH | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}` | `rename_session` | routes/studio_chat_session_manage.py |
| POST | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/delete` | `delete_session` | routes/studio_chat_session_manage.py |
| POST | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/archive` | `archive_session` | routes/studio_chat_session_manage.py |
| POST | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/unarchive` | `unarchive_session` | routes/studio_chat_session_manage.py |
| GET | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}` | `get_session` | routes/studio_chat_session_read.py |
| GET | `/workspaces/{workspace_id}/studio-chat/sessions/{session_id}/messages` | `list_messages` | routes/studio_chat_session_read.py |
| GET | `/workspaces/{workspace_id}/studio-chat/accessible-workspaces` | `list_accessible_workspaces` | routes/studio_chat_workspace.py |
| GET | `/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/workflow/active` | `read_target_workflow` | routes/studio_chat_workspace.py |
| GET | `/workspaces/{workspace_id}/studio-chat/action-requests/{request_id}` | `read_action_request` | routes/studio_chat_workspace.py |
| GET | `/workspaces/{workspace_id}/studio-chat/target-workspaces/{target_workspace_id}/runs/{run_id}/items` | `read_expansion_items` | routes/studio_chat_workspace.py |
| GET | `/workspaces/{workspace_id}/workflow-drafts/publish-request` | `get_pending_publish_request` | routes/studio_publish_requests.py |
| POST | `/workspaces/{workspace_id}/workflow-drafts/publish-request/{request_id}/confirm` | `confirm_publish_request` | routes/studio_publish_requests.py |
| POST | `/workspaces/{workspace_id}/workflow-drafts/publish-request/{request_id}/cancel` | `cancel_publish_request` | routes/studio_publish_requests.py |
| GET | `/jobs/{job_id}/runs/{run_id}/token-usage` | `get_run_token_usage` | routes/token_usage.py |
| GET | `/jobs/{job_id}/token-usage` | `get_job_token_usage` | routes/token_usage.py |
| GET | `/workspaces/{workspace_id}/token-usage` | `get_workspace_token_usage` | routes/token_usage.py |
| GET | `/admin/token-usage-pricing` | `get_token_usage_pricing` | routes/token_usage_pricing.py |
| PUT | `/admin/token-usage-pricing` | `put_token_usage_pricing` | routes/token_usage_pricing.py |
| GET | `/worker/status` | `worker_status` | routes/worker.py |
| POST | `/worker/pause` | `pause_worker` | routes/worker.py |
| POST | `/worker/resume` | `resume_worker` | routes/worker.py |
| POST | `/workspaces/{workspace_id}/workflow-drafts/compare` | `compare_workflow_draft_route` | routes/workflow_draft_compare.py |
| POST | `/workspaces/{workspace_id}/workflow-drafts/validate` | `validate_workflow_draft` | routes/workflow_draft_publish.py |
| POST | `/workspaces/{workspace_id}/workflow-drafts/publish` | `publish_draft` | routes/workflow_draft_publish.py |
| GET | `/workspaces/{workspace_id}/workflow-draft` | `get_draft` | routes/workflow_draft_store.py |
| PUT | `/workspaces/{workspace_id}/workflow-draft` | `put_draft` | routes/workflow_draft_store.py |
| GET | `/workspaces/{workspace_id}/nodes/{node_key}/code` | `get_node_code` | routes/workflow_node_codes.py |
| PUT | `/workspaces/{workspace_id}/nodes/{node_key}/code` | `save_node_code_draft` | routes/workflow_node_codes.py |
| POST | `/workspaces/{workspace_id}/nodes/{node_key}/code/publish` | `publish_node_code` | routes/workflow_node_codes.py |
| GET | `/workspaces/{workspace_id}/nodes/{node_key}/code/versions` | `list_node_code_versions` | routes/workflow_node_codes.py |
| GET | `/workspaces/{workspace_id}/nodes/{node_key}/code/versions/{version}` | `get_node_code_version` | routes/workflow_node_codes.py |
| POST | `/workspaces/{workspace_id}/nodes/{node_key}/code/rollback` | `rollback_node_code` | routes/workflow_node_codes.py |
| DELETE | `/workspaces/{workspace_id}/nodes/{node_key}/code` | `archive_node_code` | routes/workflow_node_codes.py |
| GET | `/workflow-node-code-template` | `get_node_code_template` | routes/workflow_node_codes.py |
| POST | `/workspaces/{workspace_id}/workflow/node-prompt-preview` | `preview_node_prompt_route` | routes/workflow_node_prompt_route.py |
| GET | `/workspaces/{workspace_id}/workflow-revisions` | `list_workflow_revisions` | routes/workflow_revisions.py |
| GET | `/workspaces/{workspace_id}/workflow-revisions/active` | `get_active_workflow_revision` | routes/workflow_revisions.py |
| GET | `/workspaces/{workspace_id}/workflow-revisions/{revision_id}` | `get_workflow_revision_detail` | routes/workflow_revisions.py |
| PATCH | `/workspaces/{workspace_id}/workflow-runtime` | `save_runtime` | routes/workflow_runtime.py |
| GET | `/workspaces/{workspace_id}/workflow-runtime/versions` | `list_runtime_versions` | routes/workflow_runtime.py |
| POST | `/workspaces/{workspace_id}/workflow-runtime/rollback` | `rollback_runtime` | routes/workflow_runtime.py |
| GET | `/agent-catalog` | `get_agent_catalog` | routes/workspace_agent_catalog.py |
| GET | `/workspaces/{workspace_id}/execution-configuration` | `get_workspace_execution_configuration` | routes/workspace_agent_catalog.py |
| GET | `/workspaces/{workspace_id}/agent-routes` | `get_workspace_agent_routes` | routes/workspace_agent_routes.py |
| GET | `/workspaces/{workspace_id}/agent-provenance` | `get_workspace_agent_provenance` | routes/workspace_agent_routes.py |
| POST | `/workspaces/{workspace_id}/api-tokens` | `create_api_token` | routes/workspace_api_tokens.py |
| GET | `/workspaces/{workspace_id}/api-tokens` | `list_api_tokens` | routes/workspace_api_tokens.py |
| DELETE | `/workspaces/{workspace_id}/api-tokens/{token_id}` | `revoke_api_token` | routes/workspace_api_tokens.py |
| PUT | `/workspaces/{workspace_id}/configuration` | `replace_workspace_configuration` | routes/workspace_configuration.py |
| GET | `/workspaces/{workspace_id}/release-manifest` | `get_workspace_release_manifest` | routes/workspace_release_manifests.py |
| PUT | `/workspaces/{workspace_id}/release-manifest` | `update_workspace_release_manifest` | routes/workspace_release_manifests.py |
| GET | `/workspaces/{workspace_id}/release-manifest/revisions` | `list_workspace_release_manifest_revisions` | routes/workspace_release_manifests.py |
| GET | `/workspaces/{workspace_id}/node-runs` | `list_workspace_runs` | routes/workspace_runs.py |
| GET | `/workspaces/{workspace_id}/dag` | `get_workspace_dag` | routes/workspace_runs.py |
| GET | `/workspaces/{workspace_id}/runtime-models` | `get_workspace_runtime_models` | routes/workspace_runtime_models.py |
| GET | `/workspaces/{workspace_id}/secrets` | `list_workspace_secrets` | routes/workspace_secrets.py |
| PUT | `/workspaces/{workspace_id}/secrets/{name}` | `put_workspace_secret` | routes/workspace_secrets.py |
| DELETE | `/workspaces/{workspace_id}/secrets/{name}` | `delete_workspace_secret` | routes/workspace_secrets.py |
| GET | `/workspaces/{workspace_id}/settings` | `get_workspace_settings` | routes/workspace_settings.py |
| PATCH | `/workspaces/{workspace_id}/settings/{section}` | `update_workspace_settings_section` | routes/workspace_settings.py |
| GET | `/workspaces/{workspace_id}/skills-shared` | `get_shared_materials` | routes/workspace_shared_materials.py |
| GET | `/workspaces/{workspace_id}/skills-shared/file` | `get_shared_material_file` | routes/workspace_shared_materials.py |
| POST | `/workspaces/{workspace_id}/skills-shared/propagate` | `propagate_shared` | routes/workspace_shared_materials_propagate.py |
| GET | `/workspaces` | `list_workspaces` | routes/workspaces.py |
| POST | `/workspaces` | `create_workspace` | routes/workspaces.py |
| GET | `/workspaces/{workspace_id}` | `get_workspace` | routes/workspaces.py |
| PATCH | `/workspaces/{workspace_id}` | `update_workspace` | routes/workspaces.py |
| DELETE | `/workspaces/{workspace_id}` | `delete_workspace` | routes/workspaces.py |
| GET | `/workspaces/{workspace_id}/stats` | `get_workspace_stats` | routes/workspaces.py |
| GET | `/workspaces/{workspace_id}/events` | `workspace_events` | routes/workspaces.py |

### 数据模型

| 模型 | 类型 | 字段 | 文件 |
|------|------|------|------|
| AgentDefinition | BaseModel | capability: str, runtime: Literal['pi', 'velites'], skill: str, tools: tuple[... | app/agent_catalog/definition.py |
| AgentEnqueueConfig | BaseModel | workers: int, max_pending: int | app/configuration/executor_knobs.py |
| ResultUnpackConfig | BaseModel | workers: int | app/configuration/executor_knobs.py |
| ResultValidateConfig | BaseModel | workers: int | app/configuration/executor_knobs.py |
| AgentStockConfig | BaseModel | enabled: bool, window_seconds: int, horizon_seconds: int, min_stock: int, max... | app/configuration/executor_knobs.py |
| CodeStockConfig | BaseModel | enabled: bool, factor: float, min_stock: int, max_stock: int, refresh_seconds... | app/configuration/executor_knobs.py |
| AgentClaimConfig | BaseModel | worker_touch_interval_seconds: float | app/configuration/executor_knobs.py |
| WorkflowsRuntimeConfig | BaseModel | custom_nodes_enabled: bool, max_items_per_run: int, node_code_max_bytes: int | app/configuration/executor_runtime.py |
| AgentWorkersRuntimeConfig | BaseModel | max_archive_bytes: int, min_protocol_version: int, max_concurrent_result_comm... | app/configuration/executor_runtime.py |
| ExecutorRuntimeConfig | BaseModel | heartbeat_interval_seconds: float, lease_ttl_seconds: int, heartbeat_failure_... | app/configuration/executor_runtime.py |
| CodeCapabilityConfig | BaseModel | timeout_seconds: int, sandbox_network: bool, config_schema: dict[str, Any] | app/executors/contracts.py |
| EtagRebindCas | TypedDict | expected_etag: str, new_etag: str, storage_key: str, upload_generation: int, ... | app/jobs/queries/material_etag_identity.py |
| AgentDefinitionResponse | BaseModel | id: str, runtime: Literal['pi', 'velites'], capability: str, skill: str, tool... | app/routes/agent_catalog_contracts.py |
| AgentCatalogResponse | BaseModel | agents: list[AgentDefinitionResponse] | app/routes/agent_catalog_contracts.py |
| AgentVersionResponse | BaseModel | id: str, agent_id: str, version: int, status: Literal['draft', 'published', '... | app/routes/agent_definition_contracts.py |
| AgentVersionSummary | BaseModel | id: str, agent_id: str, version: int, status: Literal['draft', 'published', '... | app/routes/agent_definition_contracts.py |
| AgentListItem | BaseModel | agent_id: str, capability: str, runtime: str, skill: str, version: int, statu... | app/routes/agent_definition_contracts.py |
| AgentListResponse | BaseModel | agents: list[AgentListItem] | app/routes/agent_definition_contracts.py |
| AgentDetailResponse | BaseModel | agent_id: str, latest: AgentVersionResponse | None, published: AgentVersionRe... | app/routes/agent_definition_contracts.py |
| AgentVersionsResponse | BaseModel | versions: list[AgentVersionSummary] | app/routes/agent_definition_contracts.py |
| RuntimeToolEntry | BaseModel | name: str, tier: str, description: str, parameters: dict[str, Any], activatio... | app/routes/agent_runtimes_contracts.py |
| RuntimeTools | BaseModel | tools: list[RuntimeToolEntry] | app/routes/agent_runtimes_contracts.py |
| AgentRuntimesResponse | BaseModel | runtimes: dict[str, RuntimeTools] | app/routes/agent_runtimes_contracts.py |
| ClaimAgentExecutionRequest | BaseModel | worker_id: str, max_concurrency: int | None, max_code_concurrency: int | None... | app/routes/agent_worker_claim_contracts.py |
| AgentClaimResponse | BaseModel | execution_id: str, lease_id: str, workspace_id: str, job_id: str, node_key: s... | app/routes/agent_worker_claim_contracts.py |
| BatchAgentClaimResponse | BaseModel | claims: list[AgentClaimResponse] | app/routes/agent_worker_claim_contracts.py |
| BatchHeartbeatItem | BaseModel | execution_id: str, lease_id: str | app/routes/agent_worker_heartbeat_batch.py |
| BatchHeartbeatRequest | BaseModel | executions: list[BatchHeartbeatItem] | app/routes/agent_worker_heartbeat_batch.py |
| BatchHeartbeatResponse | BaseModel | renewed: list[str], lost: list[str], settled: list[str], cancelled_execution_... | app/routes/agent_worker_heartbeat_batch.py |
| RegisterAgentWorkerRequest | BaseModel | worker_id: str, name: str, runtimes: list[str], capabilities: list[str], mode... | app/routes/agent_workers_contracts.py |
| AgentWorkerWorkspace | BaseModel | workspace_id: str, workspace_name: str, token_ids: list[str] | app/routes/agent_workers_contracts.py |
| RegisterAgentWorkerResponse | BaseModel | worker_token: str, host_protocol_version: int, allowed_workspaces: list[str],... | app/routes/agent_workers_contracts.py |
| CreateAgentRegisterTokenRequest | BaseModel | workspace_id: str, label: str | app/routes/agent_workers_contracts.py |
| AgentRegisterTokenCreatedResponse | BaseModel | token_id: str, register_token: str, workspace_id: str, label: str | app/routes/agent_workers_contracts.py |
| AgentRegisterTokenSummary | BaseModel | token_id: str, workspace_id: str | None, label: str, created_at: str, revoked... | app/routes/agent_workers_contracts.py |
| AgentRegisterTokensResponse | BaseModel | tokens: list[AgentRegisterTokenSummary] | app/routes/agent_workers_contracts.py |
| AgentRegisterTokenDeleteResponse | BaseModel | token_id: str, deleted: bool, cascaded_worker_ids: list[str] | app/routes/agent_workers_contracts.py |
| AgentWorkerSummary | BaseModel | worker_id: str, name: str, runtimes: list[str], capabilities: list[str], mode... | app/routes/agent_workers_contracts.py |
| WorkerPresenceRequest | BaseModel | claim_enabled: bool | app/routes/agent_workers_contracts.py |
| AgentWorkerConsoleUrl | BaseModel | console_url: str | app/routes/agent_workers_contracts.py |
| AgentWorkerDeleteResponse | BaseModel | worker_id: str, deleted: bool | app/routes/agent_workers_contracts.py |
| AgentHeartbeatRequest | BaseModel | artifact_uploads: bool | app/routes/agent_workers_contracts.py |
| AgentHeartbeatResponse | BaseModel | cancelled_execution_ids: list[str], artifact_uploads: dict[str, dict[str, str... | app/routes/agent_workers_contracts.py |
| AgentStatusResponse | BaseModel | id: str, name: str, busy: bool | app/routes/agents.py |
| AgentsResponse | BaseModel | agents: list[AgentStatusResponse] | app/routes/agents.py |
| ArtifactUploadResponse | BaseModel | hash: str | app/routes/artifacts.py |
| LoginRequest | BaseModel | username: str, password: str | app/routes/auth_contracts.py |
| BootstrapRequest | BaseModel | username: str, password: str, display_name: str | app/routes/auth_contracts.py |
| UserResponse | BaseModel | id: str, username: str, display_name: str, role: Literal['admin', 'member'], ... | app/routes/auth_contracts.py |
| LoginResponse | BaseModel | user: UserResponse | app/routes/auth_contracts.py |
| MeResponse | BaseModel | user: UserResponse | app/routes/auth_contracts.py |
| BootstrapStatusResponse | BaseModel | available: bool | app/routes/auth_contracts.py |
| UserCreateRequest | BaseModel | username: str, password: str, display_name: str, role: Literal['admin', 'memb... | app/routes/auth_contracts.py |
| UserPatchRequest | BaseModel | display_name: str | None, role: Literal['admin', 'member'] | None, password: ... | app/routes/auth_contracts.py |
| UsersResponse | BaseModel | users: list[UserResponse] | app/routes/auth_contracts.py |
| MemberResponse | BaseModel | id: str, username: str, display_name: str, user_role: Literal['admin', 'membe... | app/routes/auth_contracts.py |
| MembersResponse | BaseModel | members: list[MemberResponse] | app/routes/auth_contracts.py |
| MemberPutRequest | BaseModel | user_id: str, role: Literal['editor', 'viewer'] | app/routes/auth_contracts.py |
| StorageStatus | BaseModel | configured: bool, reachable: bool | app/routes/common.py |
| HealthResponse | BaseModel | ok: bool, workers: dict[str, str] | None, storage: StorageStatus | None, inst... | app/routes/common.py |
| ConnectionCreate | BaseModel | key: str, type: str, display_name: str, config: dict[str, Any] | app/routes/connections_contracts.py |
| ConnectionUpdate | BaseModel | display_name: str | None, config: dict[str, Any] | None, enabled: bool | None | app/routes/connections_contracts.py |
| ConnectionTokenStatus | BaseModel | expires_at: str | None, refreshed_at: str | None | app/routes/connections_contracts.py |
| ConnectionView | BaseModel | key: str, type: str, display_name: str, config: dict[str, Any], enabled: bool... | app/routes/connections_contracts.py |
| ConnectionListResponse | BaseModel | connections: list[ConnectionView] | app/routes/connections_contracts.py |
| ConnectionKeysResponse | BaseModel | keys: list[str] | app/routes/connections_contracts.py |
| ConnectionTypeView | BaseModel | type: str, description: str, required_config_keys: list[str], secret_keys: li... | app/routes/connections_contracts.py |
| ConnectionTypesResponse | BaseModel | types: list[ConnectionTypeView] | app/routes/connections_contracts.py |
| ConnectionTestResponse | BaseModel | ok: bool, message: str | app/routes/connections_contracts.py |
| ExternalJobStatusResponse | BaseModel | job_id: str, workspace_id: str, status: str, outcome: str, created_at: dateti... | app/routes/external_artifact_contracts.py |
| ExternalArtifactListResponse | BaseModel | job_id: str, workspace_id: str, status: str, artifacts: list[ExternalArtifact... | app/routes/external_artifact_contracts.py |
| ExternalArtifactEntry | BaseModel | name: str, storage: str, node_key: str, size_bytes: int | None, content_hash:... | app/routes/external_artifact_entry_contract.py |
| FailedNodeRunItem | BaseModel | job_id: str, node_key: str, node_run_id: int, failure_category: str, failure_... | app/routes/failed_node_run_contracts.py |
| FailedNodeRunsResponse | BaseModel | runs: list[FailedNodeRunItem], next_cursor: str | None | app/routes/failed_node_run_contracts.py |
| DatabaseConnectionView | BaseModel | engine: str, host: str, port: int | None, name: str, user: str, password_set:... | app/routes/infra_connections_contracts.py |
| StorageConnectionView | BaseModel | configured: bool, backend: str, endpoint_url: str, public_endpoint_url: str, ... | app/routes/infra_connections_contracts.py |
| InfraConnectionsResponse | BaseModel | database: DatabaseConnectionView, storage: StorageConnectionView | app/routes/infra_connections_contracts.py |
| InfraConnectionTestRequest | BaseModel | target: Literal['database', 'storage'] | app/routes/infra_connections_contracts.py |
| InfraConnectionTestResponse | BaseModel | target: Literal['database', 'storage'], ok: bool, reason: str | None | app/routes/infra_connections_contracts.py |
| InstanceSettingsDocument | BaseModel | cleanup: InstanceCleanupSettings, monitoring: InstanceMonitoringSettings, hea... | app/routes/instance_settings_contracts.py |
| InstanceCleanupSettings | BaseModel | log_retention_days: int, run_dir_retention_days: int, interval_seconds: int | app/routes/instance_settings_core_contracts.py |
| InstanceMonitoringSettings | BaseModel | sample_interval_seconds: float, retention_days: int | app/routes/instance_settings_core_contracts.py |
| InstanceWorkflowsSettings | BaseModel | max_items_per_run: int, node_code_max_bytes: int | app/routes/instance_settings_execution_contracts.py |
| InstanceAgentWorkersSettings | BaseModel | max_archive_bytes: int, min_protocol_version: int, max_concurrent_result_comm... | app/routes/instance_settings_execution_contracts.py |
| InstanceAgentEnqueueSettings | BaseModel | workers: int, max_pending: int | app/routes/instance_settings_execution_contracts.py |
| InstanceResultUnpackSettings | BaseModel | workers: int | app/routes/instance_settings_execution_contracts.py |
| InstanceResultValidateSettings | BaseModel | workers: int | app/routes/instance_settings_execution_contracts.py |
| InstanceAgentClaimSettings | BaseModel | worker_touch_interval_seconds: float | app/routes/instance_settings_execution_contracts.py |
| ApprovalDecisionCreateRequest | BaseModel | verdict: ApprovalVerdict, payload: dict[str, Any], note: str, rework_target: ... | app/routes/job_approval_contracts.py |
| ApprovalDecisionResponse | BaseModel | id: str, job_id: str, node_key: str, verdict: ApprovalVerdict, note: str, rew... | app/routes/job_approval_contracts.py |
| ApprovalDecisionListResponse | BaseModel | decisions: list[ApprovalDecisionResponse] | app/routes/job_approval_contracts.py |
| ApprovalBatchResultResponse | BaseModel | job_id: str, operation: Literal['approve', 'reject'], status: Literal['succee... | app/routes/job_batch_approval.py |
| BatchApprovalJobsResponse | BaseModel | results: list[ApprovalBatchResultResponse] | app/routes/job_batch_approval.py |
| JobFilterPayload | BaseModel | status: str | None, search: str | None, workflow_version: int | None, workflo... | app/routes/job_batch_filter_contracts.py |
| JobSelectionMixin | BaseModel | job_ids: list[str] | None, filter: JobFilterPayload | None, exclude_ids: list... | app/routes/job_batch_filter_contracts.py |
| JobBatchOperationAcceptedResponse | BaseModel | operation: JobBatchOperationResponse | app/routes/job_batch_operations.py |
| JobBatchOperationResultItem | BaseModel | seq: int, result: dict[str, Any] | app/routes/job_batch_operations.py |
| JobBatchOperationResultsResponse | BaseModel | results: list[JobBatchOperationResultItem], next_cursor: str | None | app/routes/job_batch_operations.py |
| JobBatchOperationListResponse | BaseModel | operations: list[JobBatchOperationListItem], next_cursor: str | None, active_... | app/routes/job_batch_operations_listing.py |
| JobBatchOperationArchiveResponse | BaseModel | operation: JobBatchOperationListItem | app/routes/job_batch_operations_listing.py |
| JobClientTokenFields | BaseModel | client_token: str | None, source_base_id: str | None | app/routes/job_client_token_contracts.py |
| JobBatchRequest | BaseModel | entity: str, source_kind: str, question_ids: list[str], knowledge_codes: list... | app/routes/job_contracts.py |
| JobBatchResponse | BaseModel | batch: dict[str, Any], created_count: int, jobs: list[dict[str, Any]] | app/routes/job_contracts.py |
| WorkspaceCreateRequest | BaseModel | id: str, name: str, resource_config: dict[str, Any] | app/routes/job_contracts.py |
| WorkspaceUpdateRequest | BaseModel | name: str | None, description: str | None, resource_config: dict[str, Any] | ... | app/routes/job_contracts.py |
| WorkspaceSettingsResponse | BaseModel | settings: dict[str, Any] | app/routes/job_contracts.py |
| WorkspaceSettingsSectionRequest | BaseModel | workflowKey: str | None, nodeConfig: dict[str, dict[str, Any]] | None, previe... | app/routes/job_contracts.py |
| WorkspaceResponse | BaseModel | workspace: WorkspaceRecord | app/routes/job_contracts.py |
| WorkspacesResponse | BaseModel | workspaces: list[WorkspaceRecord] | app/routes/job_contracts.py |
| DeleteJobResponse | BaseModel | deleted: str | app/routes/job_contracts.py |
| ArtifactResponse | BaseModel | name: str, content: str | app/routes/job_contracts.py |
| WorkspaceRunsResponse | BaseModel | runs: list[NodeRunResponse] | app/routes/job_contracts.py |
| WorkspaceDagResponse | BaseModel | workflow: dict[str, Any], nodes: list[dict[str, Any]] | app/routes/job_contracts.py |
| CodePoolStatus | BaseModel | capacity: int, running: int, available: int | app/routes/job_contracts.py |
| WorkspaceStatsResponse | BaseModel | workspace_id: str, name: str, workflow_label: str, job_stats: dict[str, int],... | app/routes/job_contracts.py |
| DeleteWorkspaceResponse | BaseModel | deleted: str | app/routes/job_contracts.py |
| ExecutionControlSummaryResponse | BaseModel | mode: Literal['full', 'until_node'], target_node_key: str | None, paused: boo... | app/routes/job_execution_control_contracts.py |
| JobLabelCreateRequest | BaseModel | name: JobLabelName, color: JobLabelColor | None | app/routes/job_label_catalog_contracts.py |
| JobLabelPatchRequest | BaseModel | name: JobLabelName | None, color: JobLabelColor | None | app/routes/job_label_catalog_contracts.py |
| JobLabelRecordResponse | BaseModel | id: str, workspace_id: str, name: str, color: JobLabelColor, job_count: int, ... | app/routes/job_label_catalog_contracts.py |
| JobLabelCatalogResponse | BaseModel | labels: list[JobLabelRecordResponse], palette: list[JobLabelColor] | app/routes/job_label_catalog_contracts.py |
| JobLabelDeleteResponse | BaseModel | id: str, removed_job_count: int | app/routes/job_label_catalog_contracts.py |
| JobLabelAssociationDeleteResponse | BaseModel | job_id: str, label_id: str, removed: bool, label: JobLabelRecordResponse | app/routes/job_label_catalog_contracts.py |
| BatchAddJobLabelRequest | BaseModel | job_ids: list[Annotated[str, StringConstraints(min_length=1)]], label: JobLab... | app/routes/job_label_contracts.py |
| BatchAddJobLabelResponse | BaseModel | label: str, label_id: str, selected_count: int, added_count: int, existing_co... | app/routes/job_label_contracts.py |
| JobsPageResponse | BaseModel | workspace_id: str, revision: int, total: int | None, stats: dict[str, int], j... | app/routes/job_list_contracts.py |
| JobFacetsResponse | BaseModel | workspace_id: str, total: int, status_counts: dict[str, int], version_counts:... | app/routes/job_list_contracts.py |
| NodeMemoEventResponse | BaseModel | event: Literal['memo_cache_miss', 'memo_cache_defer', 'memo_cache_publication... | app/routes/job_memo_view_contracts.py |
| NodeMemoReuseResponse | BaseModel | entry_id: str, source_job_id: str, source_node_run_id: int, source_execution_... | app/routes/job_memo_view_contracts.py |
| JobMutationResultResponse | BaseModel | job_id: str, operation: Literal['rerun', 'run_to', 'continue', 'delete', 'pac... | app/routes/job_operation_contracts.py |
| BatchJobMutationResponse | BaseModel | results: list[JobMutationResultResponse] | app/routes/job_operation_contracts.py |
| JobRerunRequest | BaseModel | force_recompute: bool | None | app/routes/job_operation_contracts.py |
| UpgradeWorkflowRequest | BaseModel | mode: UpgradeMode | app/routes/job_operation_contracts.py |
| RunToRequest | BaseModel | target_node_key: str, start_node_key: str | None | app/routes/job_operation_contracts.py |
| ContinueJobRequest | BaseModel | — | app/routes/job_operation_contracts.py |
| JobRerunByFailureRequest | BaseModel | category: Literal['technical', 'business', 'unknown'], strategy: Literal['aut... | app/routes/job_rerun_by_failure_contracts.py |
| JobRerunByFailureResponse | BaseModel | results: list[JobRerunByFailureResultResponse] | app/routes/job_rerun_by_failure_contracts.py |
| JobRerunPreviewPlanResponse | BaseModel | job_id: str, planned_targets: list[str], memoize_eligible_node_keys: list[str... | app/routes/job_rerun_preview_contracts.py |
| BatchRerunPreviewResponse | BaseModel | total_count: int, eligible_count: int, plans: list[JobRerunPreviewPlanResponse] | app/routes/job_rerun_preview_contracts.py |
| StressEventRecord | BaseModel | job_id: str, kind: str | app/routes/job_stress_events.py |
| StressEventBatchRequest | BaseModel | events: list[StressEventRecord] | app/routes/job_stress_events.py |
| StressEventBatchResponse | BaseModel | recorded: int, recorded_at: float | app/routes/job_stress_events.py |
| JobNodeSummaryResponse | BaseModel | node_key: str, label: str, status: str, error_message: str, memoize: bool | N... | app/routes/job_view_contracts.py |
| JobLabelDetailResponse | BaseModel | id: str, name: str, color: str | app/routes/job_view_contracts.py |
| JobSummaryResponse | BaseModel | id: str, workspace_id: str, source_type: str, source_id: str, batch_id: str, ... | app/routes/job_view_contracts.py |
| JobsResponse | BaseModel | jobs: list[JobSummaryResponse], truncated: bool | app/routes/job_view_contracts.py |
| HydrationDeferResponse | BaseModel | inputs: list[str], reasons: list[str], rerun_nodes: list[str] | app/routes/job_view_contracts.py |
| JobNodeResponse | BaseModel | id: int, job_id: str, node_key: str, status: str, stale_reason: str, error_me... | app/routes/job_view_contracts.py |
| NodeRunResponse | BaseModel | id: int, job_id: str, node_key: str, status: str, started_at: str, finished_a... | app/routes/job_view_contracts.py |
| LogEventResponse | BaseModel | type: str, title: str, detail: str, truncated: bool | app/routes/job_view_contracts.py |
| JobLogResponse | BaseModel | run_id: int, log: str, truncated: bool, structured: list[LogEventResponse] | ... | app/routes/job_view_contracts.py |
| JobDetailResponse | BaseModel | job: JobSummaryResponse, nodes: list[JobNodeResponse], runs: list[NodeRunResp... | app/routes/job_view_contracts.py |
| MaterialBundleMemberInput | BaseModel | material_id: str, path: str | app/routes/material_bundles.py |
| MaterialBundleCreateRequest | BaseModel | name: str, members: list[MaterialBundleMemberInput] | app/routes/material_bundles.py |
| MaterialBundleMemberRecord | BaseModel | material_id: str, path: str, ordinal: int, filename: str, size_bytes: int, co... | app/routes/material_bundles.py |
| MaterialBundleRecord | BaseModel | id: str, workspace_id: str, name: str, total_size_bytes: int, file_count: int... | app/routes/material_bundles.py |
| MaterialBundleResponse | BaseModel | bundle: MaterialBundleRecord | app/routes/material_bundles.py |
| MaterialBundleListResponse | BaseModel | bundles: list[MaterialBundleRecord], total: int, limit: int, offset: int | app/routes/material_bundles.py |
| MaterialBundleDeleteResponse | BaseModel | deleted: str | app/routes/material_bundles.py |
| MaterialPresignRequest | BaseModel | filename: str, size_bytes: int, content_hash: str | None, content_type: str | app/routes/materials.py |
| MaterialRecord | BaseModel | id: str, workspace_id: str, content_hash: str, filename: str, content_type: s... | app/routes/materials.py |
| MaterialCompleteRequest | BaseModel | expected_upload_generation: int | None | app/routes/materials.py |
| MaterialPresignResponse | BaseModel | material: MaterialRecord, upload_url: str | None, upload_expires_in_seconds: ... | app/routes/materials.py |
| MaterialResponse | BaseModel | material: MaterialRecord | app/routes/materials.py |
| MaterialListResponse | BaseModel | materials: list[MaterialRecord], total: int, limit: int, offset: int | app/routes/materials.py |
| MaterialDeleteResponse | BaseModel | deleted: str | app/routes/materials.py |
| MetricBucket | BaseModel | bucket_start: str, online_workers: int, online_workers_max: int, active_execu... | app/routes/metrics_contracts.py |
| OpsMetricsResponse | BaseModel | granularity: Literal['6h', '24h', '30d'], buckets: list[MetricBucket], summar... | app/routes/metrics_contracts.py |
| QueueSummary | BaseModel | queued: int, oldest_queued_at: str | None, recent_hour_unclaimable_failed: int | app/routes/metrics_queue_contracts.py |
| QueueAlert | BaseModel | kind: Literal['blocked', 'stalled'], at: str | None, reasons: dict[str, int] | app/routes/metrics_queue_contracts.py |
| RecentHourTokenSummary | BaseModel | input_tokens: int, output_tokens: int, cache_read_tokens: int, total_tokens: ... | app/routes/metrics_summary_contracts.py |
| RecentHourRunSummary | BaseModel | completed: int, failed: int, duration_p50_seconds: float | None, duration_p95... | app/routes/metrics_summary_contracts.py |
| OpsMetricsSummary | BaseModel | online_workers: int | None, active_executions: int | None, recent_hour_tokens... | app/routes/metrics_summary_contracts.py |
| StorageAlert | BaseModel | kind: str, severity: Literal['info', 'warning', 'critical'] | app/routes/ops_storage_contracts.py |
| SeaweedVolumeMetrics | BaseModel | volume_id: int, replica: int, size_bytes: int, deleted_bytes: int, compact_re... | app/routes/ops_storage_contracts.py |
| OpsStorageResponse | BaseModel | deployment: str, storage_backend: str, host_metrics_applicable: bool, collect... | app/routes/ops_storage_contracts.py |
| WorkspacePackageRetryRequest | BaseModel | idempotency_key: str | None | app/routes/package_contracts.py |
| WorkspacePackageResultResponse | BaseModel | job_id: str, status: Literal['succeeded', 'failed'], reason_code: str | None,... | app/routes/package_contracts.py |
| WorkspacePackageResponse | BaseModel | results: list[WorkspacePackageResultResponse], succeeded_count: int, failed_c... | app/routes/package_contracts.py |
| WorkspacePackageStatusResetResponse | BaseModel | results: list[WorkspacePackageResultResponse], succeeded_count: int, failed_c... | app/routes/package_contracts.py |
| WorkspacePackageUpdate | BaseModel | name: PackageName | None, locked: bool | None | app/routes/package_history_contracts.py |
| WorkspacePackageItemResponse | BaseModel | id: int, kind: str, name: str, path: str, video_count: int, size_bytes: int, ... | app/routes/package_history_contracts.py |
| WorkspacePackagesResponse | BaseModel | packages: list[WorkspacePackageItemResponse], next_cursor: str | None | app/routes/package_history_contracts.py |
| WorkspacePackageDeleteResponse | BaseModel | deleted: bool, operation: PackageLifecycleOperationRecord | None | app/routes/package_history_contracts.py |
| WorkspacePackageUpdateResponse | BaseModel | id: int, name: str | None, locked: bool | None, updated_at: str | None | app/routes/package_history_contracts.py |
| _StrictModel | BaseModel | — | app/routes/package_lifecycle_contracts.py |
| PackageShareCreateRequest | BaseModel | target_workspace_id: str, idempotency_key: str | app/routes/package_share_contracts.py |
| PackageShareBundleRecord | BaseModel | id: str, source_job_id: str, file_count: int | app/routes/package_share_contracts.py |
| PackageShareReceipt | BaseModel | id: str, source_workspace_id: str, source_package_id: int, target_workspace_i... | app/routes/package_share_contracts.py |
| PackageShareResponse | BaseModel | share: PackageShareReceipt | app/routes/package_share_contracts.py |
| MaterialProvenanceRecord | BaseModel | id: str, material_id: str, workspace_id: str, source_kind: str, source_worksp... | app/routes/package_share_contracts.py |
| MaterialProvenanceResponse | BaseModel | provenances: list[MaterialProvenanceRecord] | app/routes/package_share_contracts.py |
| _StrictModel | BaseModel | — | app/routes/package_share_lifecycle_contracts.py |
| QualitySampleFilters | BaseModel | node_keys: list[str] | None, statuses: list[str] | None, since: datetime | No... | app/routes/quality_contracts.py |
| QualitySampleBatchCreateRequest | BaseModel | name: str, filters: QualitySampleFilters, sample_size: int, seed: str | None | app/routes/quality_contracts.py |
| QualitySampleBatch | BaseModel | id: str, workspace_id: str, name: str, filters: dict[str, Any], sample_size: ... | app/routes/quality_contracts.py |
| QualitySampleBatchListResponse | BaseModel | batches: list[QualitySampleBatch] | app/routes/quality_contracts.py |
| QualityLabel | BaseModel | id: str, item_id: str, target: str, verdict: str, reason_codes: list[str], no... | app/routes/quality_contracts.py |
| QualitySampleItem | BaseModel | id: str, batch_id: str, node_run_id: int, job_id: str, node_key: str, capabil... | app/routes/quality_contracts.py |
| QualitySampleBatchDetailResponse | BaseModel | batch: QualitySampleBatch, items: list[QualitySampleItem], total: int | app/routes/quality_contracts.py |
| QualityArtifactContent | BaseModel | name: str, content: str, truncated: bool | app/routes/quality_contracts.py |
| QualitySampleItemDetailResponse | BaseModel | item: QualitySampleItem, labels: list[QualityLabel], artifacts: list[QualityA... | app/routes/quality_contracts.py |
| QualityLabelCreateRequest | BaseModel | verdict: LabelVerdict, reason_codes: list[str], note: str, replay_id: str | N... | app/routes/quality_contracts.py |
| QualityLabelResponse | BaseModel | label: QualityLabel | app/routes/quality_contracts.py |
| QualityReplayCreateRequest | BaseModel | revision_id: str | None, use_draft: bool | app/routes/quality_contracts.py |
| QualityReplay | BaseModel | id: str, item_id: str, agent_id: str, agent_version: int | None, revision_id:... | app/routes/quality_contracts.py |
| QualityReplayResponse | BaseModel | replay: QualityReplay | app/routes/quality_contracts.py |
| QualityReplayListResponse | BaseModel | replays: list[QualityReplay] | app/routes/quality_contracts.py |
| QualityReplayProfileOption | BaseModel | source: Literal['revision', 'draft'], revision_id: str | None, revision_versi... | app/routes/quality_contracts.py |
| QualityReplayProfileOptionsResponse | BaseModel | options: list[QualityReplayProfileOption] | app/routes/quality_contracts.py |
| QualityReplayDetailResponse | BaseModel | replay: QualityReplay, labels: list[QualityLabel], artifacts: list[QualityArt... | app/routes/quality_contracts.py |
| QualityConfusionMatrix | BaseModel | tp: int, fp: int, fn: int, tn: int, precision: float | None, recall: float | ... | app/routes/quality_contracts.py |
| QualityStatsGroup | BaseModel | node_key: str, skill_version: str, provider: str, model: str, runs: int, succ... | app/routes/quality_contracts.py |
| QualityBatchStatsResponse | BaseModel | batch_id: str, groups: list[QualityStatsGroup] | app/routes/quality_contracts.py |
| ReleasePackageJobsResponse | BaseModel | jobs: list[ReleasePackageJobResponse], next_cursor: str | None | app/routes/release_package_contracts.py |
| ReleasePackageItemRecord | BaseModel | id: str, seq: int, package_id: int, job_id: str, workflow_revision_id: str, n... | app/routes/release_package_contracts.py |
| ReleasePackageItemsResponse | BaseModel | items: list[ReleasePackageItemRecord], next_cursor: str | None | app/routes/release_package_contracts.py |
| FeedingGateFields | BaseModel | feeding_gated: bool | None, workspace_backlog: int | None, watermark: int | N... | app/routes/run_batch_record.py |
| RunBatchListResponse | BaseModel | batches: list[RunBatchListItem], next_cursor: str | None, active_count: int | app/routes/run_batches_contracts.py |
| RunBatchArchiveResponse | BaseModel | batch: RunBatchListItem | app/routes/run_batches_contracts.py |
| RunCreateRequest | BaseModel | items: list[RunItem], mode: Literal['sync', 'async'] | None | app/routes/run_contracts.py |
| RunSharedResourceRecord | BaseModel | resource_id: str, name: str, version: int, manifest_hash: str, source: Shared... | app/routes/run_contracts.py |
| RunRecord | BaseModel | id: str, workspace_id: str, source_kind: str, status: str, created_count: int... | app/routes/run_contracts.py |
| RunCreateResponse | BaseModel | run: RunRecord, created_count: int, job_ids: list[str], skipped_count: int | app/routes/run_contracts.py |
| RunListResponse | BaseModel | runs: list[RunRecord] | app/routes/run_contracts.py |
| RunAcceptedResponse | BaseModel | run: RunRecord, batch: RunBatchRecord | app/routes/run_contracts.py |
| RunJobStats | BaseModel | total: int, by_status: dict[str, int] | app/routes/run_contracts.py |
| RunDetailResponse | BaseModel | run: RunRecord, job_stats: RunJobStats, batch: RunBatchRecord | None | app/routes/run_contracts.py |
| RunExpansionRuntimeNodeResponse | BaseModel | key: str, label: str, config_schema: dict[str, Any] | app/routes/run_expansion_contracts.py |
| RunExpansionRuntimeResponse | BaseModel | run_expansion: WorkflowRunExpansionResponse | None, node: RunExpansionRuntime... | app/routes/run_expansion_contracts.py |
| RunExpansionItemRecord | BaseModel | position: int, source_job_id: str, bundle_id: str, params: dict[str, Any], ti... | app/routes/run_expansion_contracts.py |
| RunExpansionItemsResponse | BaseModel | items: list[RunExpansionItemRecord], total: int, next_cursor: int | None, pla... | app/routes/run_expansion_contracts.py |
| RunItemSourceRecord | BaseModel | source_workspace_id: str, source_package_id: int, source_package_item_id: str... | app/routes/run_expansion_contracts.py |
| JobInputSourcesResponse | BaseModel | job_id: str, run_id: str, item_index: int | None, params: dict[str, Any], sou... | app/routes/run_expansion_contracts.py |
| RunItemMaterial | BaseModel | type: Literal['material'], material_id: str, client_token: _ClientToken, para... | app/routes/run_item_contracts.py |
| RunItemRef | BaseModel | type: Literal['ref'], connection_key: str, external_id: str, params: dict[str... | app/routes/run_item_contracts.py |
| RunItemBundle | BaseModel | type: Literal['bundle'], bundle_id: str, client_token: _ClientToken, params: ... | app/routes/run_item_contracts.py |
| RunItemText | BaseModel | type: Literal['text'], content: str, filename: str | None, client_token: _Cli... | app/routes/run_item_contracts.py |
| SharedResourceRunConfirmationNodeRecord | BaseModel | node_key: str, resource_ids: list[str] | app/routes/run_shared_resource_contracts.py |
| SharedResourceRunConfirmationResourceRecord | BaseModel | resource_id: str, name: str, version: int | None, access_status: str | app/routes/run_shared_resource_contracts.py |
| SharedResourceRunConfirmationResponse | BaseModel | nodes: list[SharedResourceRunConfirmationNodeRecord], resources: list[SharedR... | app/routes/run_shared_resource_contracts.py |
| ProfileBucket | BaseModel | bucket_start: str, intake_runs: int, intake_items: int, pass_count: int, pass... | app/routes/runtime_profile_bucket.py |
| ProfileVerdict | BaseModel | stage: str, conclusion: str, evidence: dict[str, object] | app/routes/runtime_profile_contracts.py |
| RuntimeProfileResponse | BaseModel | buckets: list[ProfileBucket], verdict: ProfileVerdict | app/routes/runtime_profile_contracts.py |
| SharedResourceSourceInput | BaseModel | type: Literal['material', 'bundle'], id: str | app/routes/shared_resource_contracts.py |
| SharedResourceCreateRequest | BaseModel | name: str, source: SharedResourceSourceInput, idempotency_key: str | app/routes/shared_resource_contracts.py |
| SharedResourceVersionCreateRequest | BaseModel | source: SharedResourceSourceInput, idempotency_key: str | app/routes/shared_resource_contracts.py |
| SharedResourceShareRequest | BaseModel | target_workspace_id: str | app/routes/shared_resource_contracts.py |
| SharedResourceSelectionRequest | BaseModel | version: int, expected_revision: int | app/routes/shared_resource_contracts.py |
| SharedResourceSourceMaterialRecord | BaseModel | material_id: str, path: str, upload_generation: int, sha256: str, size_bytes:... | app/routes/shared_resource_contracts.py |
| SharedResourceSourceRecord | BaseModel | type: str, id: str, workspace_id: str, materials: list[SharedResourceSourceMa... | app/routes/shared_resource_contracts.py |
| SharedResourceFileRecord | BaseModel | path: str, sha256: str, size_bytes: int, content_type: str | app/routes/shared_resource_contracts.py |
| SharedResourceVersionRecord | BaseModel | id: str, resource_id: str, version: int, manifest_hash: str, source: SharedRe... | app/routes/shared_resource_contracts.py |
| SharedResourceCurrentSelectionRecord | BaseModel | version_id: str, version: int, manifest_hash: str, revision: int, selected_by... | app/routes/shared_resource_contracts.py |
| SharedResourceRecord | BaseModel | id: str, name: str, owner_workspace_id: str, is_owner: bool, access_status: s... | app/routes/shared_resource_contracts.py |
| SharedResourceGrantRecord | BaseModel | id: str, resource_id: str, workspace_id: str, workspace_name: str, status: st... | app/routes/shared_resource_contracts.py |
| SharedResourceSelectionRecord | BaseModel | workspace_id: str, resource_id: str, version_id: str, version: int, manifest_... | app/routes/shared_resource_contracts.py |
| SharedResourceResponse | BaseModel | resource: SharedResourceRecord | app/routes/shared_resource_contracts.py |
| SharedResourceListResponse | BaseModel | resources: list[SharedResourceRecord], total: int, limit: int, offset: int | app/routes/shared_resource_contracts.py |
| SharedResourceVersionResponse | BaseModel | version: SharedResourceVersionRecord | app/routes/shared_resource_contracts.py |
| SharedResourceVersionListResponse | BaseModel | versions: list[SharedResourceVersionRecord] | app/routes/shared_resource_contracts.py |
| SharedResourceShareResponse | BaseModel | grant: SharedResourceGrantRecord, duplicate: bool | app/routes/shared_resource_contracts.py |
| SharedResourceGrantResponse | BaseModel | grant: SharedResourceGrantRecord | app/routes/shared_resource_contracts.py |
| SharedResourceGrantListResponse | BaseModel | grants: list[SharedResourceGrantRecord] | app/routes/shared_resource_contracts.py |
| SharedResourceSelectionResponse | BaseModel | selection: SharedResourceSelectionRecord | app/routes/shared_resource_contracts.py |
| SharedResourceDeleteVersionResponse | BaseModel | deleted: str, version: int, version_id: str, physical_objects_deleted: bool | app/routes/shared_resource_contracts.py |
| SkillFileResponse | BaseModel | path: str, size: int, content: str, truncated: bool | app/routes/skill_contracts.py |
| SkillDetailResponse | BaseModel | key: str, ref: str, commit: str, available: bool, tags: list[str], files: lis... | app/routes/skill_contracts.py |
| SkillValidateRequest | BaseModel | path: str | app/routes/skill_contracts.py |
| SkillValidateResponse | BaseModel | valid: bool, path: str, skill_key: str | None, error: str | None, tags: list[... | app/routes/skill_contracts.py |
| SkillTagsResponse | BaseModel | path: str, tags: list[str], latest_tag: str | None | app/routes/skill_contracts.py |
| SkillDirectoriesResponse | BaseModel | workspace_id: str, directories: list[str] | app/routes/skill_directories_contracts.py |
| _StrictModel | BaseModel | — | app/routes/studio_agent_action_request_contracts.py |
| _StrictModel | BaseModel | — | app/routes/studio_agent_authoring_action_contracts.py |
| StudioAgentTargetSharedMaterialsResponse | BaseModel | workspace_id: str, map: dict[str, Any] | None, files: list[SharedMaterialFile... | app/routes/studio_agent_authoring_reads.py |
| StudioContextNode | BaseModel | key: str, capability: str | app/routes/studio_agent_context_contracts.py |
| StudioContextEdge | BaseModel | source: str, target: str | app/routes/studio_agent_context_contracts.py |
| StudioContextWorkflow | BaseModel | workflow_key: str, version: int, nodes: list[StudioContextNode], edges: list[... | app/routes/studio_agent_context_contracts.py |
| StudioChatContextResponse | BaseModel | workspace_id: str, selected_node_key: str | None, draft_yaml: str | None, wor... | app/routes/studio_agent_context_contracts.py |
| StudioAgentAccessibleWorkspace | BaseModel | id: str, name: str, effective_role: Literal['viewer', 'editor', 'admin'] | app/routes/studio_agent_cross_workspace_contracts.py |
| StudioAgentAccessibleWorkspacesResponse | BaseModel | home_workspace_id: str | None, workspaces: list[StudioAgentAccessibleWorkspace] | app/routes/studio_agent_cross_workspace_contracts.py |
| StudioAgentTargetJobDetail | BaseModel | job: StudioAgentJobView, nodes: list[StudioAgentJobNode], runs: list[StudioAg... | app/routes/studio_agent_cross_workspace_contracts.py |
| StudioAgentWorkflowDraftSaveRequest | BaseModel | definition_yaml: str, base_generation: int | app/routes/studio_agent_draft_tools.py |
| StudioAgentWorkflowDraftResponse | BaseModel | definition_yaml: str | None, updated_at: str | None, definition_hash: str | N... | app/routes/studio_agent_draft_tools.py |
| StudioAgentJobSummaryNode | BaseModel | node_key: str, label: str, status: str, error_message: str | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentJobView | BaseModel | id: str, title: str, status: str, outcome: str, created_at: datetime | None, ... | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentJobListResponse | BaseModel | jobs: list[StudioAgentJobView], returned: int, limit: int, next_cursor: str |... | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentJobNode | BaseModel | node_key: str, label: str, capability: str, status: str, error_message: str, ... | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentJobRun | BaseModel | id: int, node_key: str, status: str, error_message: str, started_at: datetime... | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentSuggestedAction | BaseModel | action: str, job_id: str, node_key: str, label: str, requires_confirmation: b... | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentJobDetail | BaseModel | job: StudioAgentJobView, nodes: list[StudioAgentJobNode], runs: list[StudioAg... | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentJobLogsResponse | BaseModel | job_id: str, run_id: int, node_key: str, status: str, error_message: str, log... | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentArtifactResponse | BaseModel | name: str, content: str, truncated: bool | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentJobCompareNode | BaseModel | node_key: str, status_a: str, status_b: str, error_a: str, error_b: str, chan... | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentJobCompareSummary | BaseModel | nodes_changed: int, newly_failed: list[str], recovered: list[str] | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentJobCompareResponse | BaseModel | job_a: StudioAgentJobView, job_b: StudioAgentJobView, nodes: list[StudioAgent... | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentRecentFailure | BaseModel | job_id: str, node_key: str, failure_category: str, error_message: str, finish... | app/routes/studio_agent_job_tool_contracts.py |
| StudioAgentJobContextResponse | BaseModel | session_id: str, workspace_id: str, focus_node_key: str | None, job: StudioAg... | app/routes/studio_agent_job_tool_contracts.py |
| PreviewPanelVersionResponse | BaseModel | id: str, workspace_id: str | None, entity_key: str, version: int, status: Lit... | app/routes/studio_agent_preview_contracts.py |
| PreviewPanelStateResponse | BaseModel | published: PreviewPanelVersionResponse | None, draft: PreviewPanelVersionResp... | app/routes/studio_agent_preview_contracts.py |
| PreviewPanelPublishedResponse | BaseModel | published: PreviewPanelVersionResponse | None | app/routes/studio_agent_preview_contracts.py |
| PreviewPanelPublishRequest | BaseModel | expected_hash: str | app/routes/studio_agent_preview_contracts.py |
| PreviewPanelDraftRequest | BaseModel | html: str, change_note: str | None | app/routes/studio_agent_preview_contracts.py |
| PreviewContextJobSummary | BaseModel | id: str, status: str | None, source_type: str | None, source_id: str | None, ... | app/routes/studio_agent_preview_contracts.py |
| PreviewContextResponse | BaseModel | workspace_id: str, recent_jobs: list[PreviewContextJobSummary], selected_job:... | app/routes/studio_agent_preview_contracts.py |
| SharedMaterialFileWrite | BaseModel | path: str, content: str | app/routes/studio_agent_shared_contracts.py |
| SharedMaterialsSaveRequest | BaseModel | files: list[SharedMaterialFileWrite] | app/routes/studio_agent_shared_contracts.py |
| SharedMaterialFile | BaseModel | path: str, size: int, content: str, truncated: bool | app/routes/studio_agent_shared_contracts.py |
| SharedMaterialsResponse | BaseModel | workspace_id: str, map: dict[str, Any] | None, files: list[SharedMaterialFile] | app/routes/studio_agent_shared_contracts.py |
| SkillValidateToolResponse | BaseModel | key: str, valid: bool, errors: list[SkillValidationIssue], warnings: list[Ski... | app/routes/studio_agent_skill_contracts.py |
| SkillVersionFileWrite | BaseModel | path: str, content: str | app/routes/studio_agent_skill_contracts.py |
| SkillSaveVersionRequest | BaseModel | files: list[SkillVersionFileWrite], new_tag: str, message: str | app/routes/studio_agent_skill_contracts.py |
| SkillSaveVersionResponse | BaseModel | key: str, tag: str, commit: str, files: list[str], synced_files: list[str], w... | app/routes/studio_agent_skill_contracts.py |
| SkillCreateRequest | BaseModel | skill_name: str, files: list[SkillVersionFileWrite], new_tag: str, message: str | app/routes/studio_agent_skill_contracts.py |
| SkillCreateResponse | BaseModel | key: str, tag: str, commit: str | app/routes/studio_agent_skill_contracts.py |
| SkillValidationIssue | BaseModel | path: str, error: str | app/routes/studio_agent_skill_validation_contracts.py |
| SkillValidationWarning | BaseModel | path: str, error: str | app/routes/studio_agent_skill_validation_contracts.py |
| StudioAgentTargetWorkflowDefinitionResponse | BaseModel | key: str, label: str, intake: WorkflowIntakeResponse, nodes: list[StudioAgent... | app/routes/studio_agent_target_workflow_contracts.py |
| StudioAgentTargetActiveWorkflowResponse | BaseModel | state: Literal['active', 'empty'], revision: WorkflowRevisionSummary | None, ... | app/routes/studio_agent_target_workflow_contracts.py |
| StudioAgentTokenMintRequest | BaseModel | ttl_hours: int | app/routes/studio_agent_token_contracts.py |
| StudioAgentTokenMintResponse | BaseModel | id: str, token: str, expires_at: str | app/routes/studio_agent_token_contracts.py |
| StudioAgentTokenEntry | BaseModel | id: str, created_at: str, expires_at: str, revoked_at: str | None | app/routes/studio_agent_token_contracts.py |
| StudioAgentTokensResponse | BaseModel | tokens: list[StudioAgentTokenEntry] | app/routes/studio_agent_token_contracts.py |
| StudioAgentTokenRevokeResponse | BaseModel | id: str, revoked: bool | app/routes/studio_agent_token_contracts.py |
| StudioAgentActiveWorkflowResponse | BaseModel | state: Literal['active', 'empty'], workflow_key: str | None, revision: Workfl... | app/routes/studio_agent_tool_contracts.py |
| StudioAgentAgentVersionsResponse | BaseModel | versions: list[AgentVersionResponse] | app/routes/studio_agent_tool_contracts.py |
| StudioAgentRegistryEntry | BaseModel | id: str, label: str, command: str, args: list[str], source: Literal['manual',... | app/routes/studio_agents_admin_contracts.py |
| StudioAgentRegistryDocument | BaseModel | api_base: str, agents: list[StudioAgentRegistryEntry] | app/routes/studio_agents_admin_contracts.py |
| StudioAgentDetection | BaseModel | detected: bool, path: str | None, version: str | None | app/routes/studio_agents_admin_contracts.py |
| StudioAgentSkillVersionPreviewResponse | BaseModel | skill: SkillDetailResponse, effective_files: list[StudioAgentAuthoringFile], ... | app/routes/studio_chat_authoring_contracts.py |
| StudioChatAllowAllRequest | BaseModel | enabled: bool | app/routes/studio_chat_config.py |
| StudioChatSetModeRequest | BaseModel | mode_id: str | app/routes/studio_chat_config.py |
| StudioChatSetConfigOptionRequest | BaseModel | config_id: str, value: str | app/routes/studio_chat_config.py |
| StudioChatAgentOption | BaseModel | id: str, label: str | app/routes/studio_chat_contracts.py |
| StudioChatAgentsResponse | BaseModel | agents: list[StudioChatAgentOption] | app/routes/studio_chat_contracts.py |
| StudioChatSessionCreateRequest | BaseModel | agent_id: str, title: str | app/routes/studio_chat_contracts.py |
| StudioChatSessionRecord | BaseModel | id: str, workspace_id: str, home_workspace_id: str, home_generation: int, use... | app/routes/studio_chat_contracts.py |
| StudioChatHomeSwitchRequest | BaseModel | target_workspace_id: str, expected_generation: int, intent_id: str | app/routes/studio_chat_contracts.py |
| StudioChatSessionUpdateRequest | BaseModel | title: str | app/routes/studio_chat_contracts.py |
| StudioChatSessionDeleteResponse | BaseModel | deleted: str | app/routes/studio_chat_contracts.py |
| StudioChatSessionResponse | BaseModel | session: StudioChatSessionRecord | app/routes/studio_chat_contracts.py |
| StudioChatSessionsResponse | BaseModel | sessions: list[StudioChatSessionRecord], retention_days: int | app/routes/studio_chat_contracts.py |
| StudioChatMessageCreateRequest | BaseModel | text: str | app/routes/studio_chat_contracts.py |
| StudioChatMessageRecord | BaseModel | id: str, session_id: str, kind: MessageKind, role: MessageRole, content: dict... | app/routes/studio_chat_contracts.py |
| StudioChatMessageResponse | BaseModel | message: StudioChatMessageRecord | app/routes/studio_chat_contracts.py |
| StudioChatMessagesResponse | BaseModel | messages: list[StudioChatMessageRecord], has_more: bool | app/routes/studio_chat_contracts.py |
| StudioChatContextUpdateRequest | BaseModel | selected_node_key: str | None, draft_yaml: str | None | app/routes/studio_chat_contracts.py |
| StudioChatPermissionAnswerRequest | BaseModel | option_id: str | None, deny: bool | app/routes/studio_chat_contracts.py |
| StudioChatPermissionAnswerResponse | BaseModel | resolved: str | app/routes/studio_chat_contracts.py |
| StudioPublishRequestRecord | BaseModel | id: str, workspace_id: str, chat_session_id: str | None, status: str, created... | app/routes/studio_publish_request_contracts.py |
| StudioAgentPublishRequestResponse | BaseModel | request: StudioPublishRequestRecord | app/routes/studio_publish_request_contracts.py |
| StudioAgentPublishRequestStatusResponse | BaseModel | request: StudioPublishRequestRecord | app/routes/studio_publish_request_contracts.py |
| StudioPublishRequestPendingResponse | BaseModel | request: StudioPublishRequestRecord | None | app/routes/studio_publish_request_contracts.py |
| StudioPublishRequestResolveResponse | BaseModel | request: StudioPublishRequestRecord | app/routes/studio_publish_request_contracts.py |
| TokenUsageRunItem | BaseModel | run_id: int, node_key: str, status: str, usage: RunUsage | None, reason: str ... | app/routes/token_usage_contracts.py |
| TokenUsageTotal | BaseModel | message_count: int, input_tokens: int, output_tokens: int, cache_read_tokens:... | app/routes/token_usage_contracts.py |
| TokenUsageJobResponse | BaseModel | job_id: str, runs: list[TokenUsageRunItem], total: TokenUsageTotal, runs_with... | app/routes/token_usage_contracts.py |
| TokenUsageWorkspaceResponse | BaseModel | workspace_id: str, currency: str, summary: TokenUsageSummary, groups: list[To... | app/routes/token_usage_contracts.py |
| TokenUsagePricingRate | BaseModel | provider: str, model: str, input_per_1m: float, output_per_1m: float, cache_r... | app/routes/token_usage_pricing_contracts.py |
| TokenUsagePricingConfigResponse | BaseModel | currency: str, pricing: list[TokenUsagePricingRate] | app/routes/token_usage_pricing_contracts.py |
| TokenUsagePricingConfigUpdate | BaseModel | currency: str, pricing: list[TokenUsagePricingRate] | app/routes/token_usage_pricing_contracts.py |
| RunUsageCost | BaseModel | currency: str, input: float | None, output: float | None, cache_read: float |... | app/routes/token_usage_run_contracts.py |
| RunUsage | BaseModel | node_run_id: int, node_key: str, provider: str, model: str, skill_version: st... | app/routes/token_usage_run_contracts.py |
| TokenUsageCostBreakdown | BaseModel | currency: str, input: float | None, output: float | None, cache_read: float |... | app/routes/token_usage_run_contracts.py |
| TokenUsageRunResponse | BaseModel | job_id: str, run_id: int, usage: RunUsage | None, reason: str | None | app/routes/token_usage_run_contracts.py |
| TokenUsageWorkspaceGroup | BaseModel | group_key: str, node_key: str, provider: str, model: str, skill_version: str,... | app/routes/token_usage_workspace_group_contract.py |
| WorkerStatusResponse | BaseModel | paused: bool | app/routes/worker.py |
| WorkflowSummaryResponse | BaseModel | key: str, label: str | app/routes/workflow_contracts.py |
| WorkflowIntakeModeResponse | BaseModel | key: str, label: str, input_field: str | app/routes/workflow_contracts.py |
| WorkflowIntakeResponse | BaseModel | modes: list[WorkflowIntakeModeResponse] | app/routes/workflow_contracts.py |
| WorkflowConditionResponse | BaseModel | artifact: str, path: str, equals: Any | app/routes/workflow_contracts.py |
| WorkflowEdgeResponse | BaseModel | source: str, target: str, condition: WorkflowConditionResponse | None | app/routes/workflow_contracts.py |
| WorkflowResponse | BaseModel | workflow: WorkflowDefinitionResponse | app/routes/workflow_contracts.py |
| WorkflowDraftCompareRequest | BaseModel | definition_yaml: str, allow_missing_baseline: bool | app/routes/workflow_draft_compare_contracts.py |
| WorkflowDraftCompareError | BaseModel | category: str, message: str, line: int | None, column: int | None, node_key: ... | app/routes/workflow_draft_compare_contracts.py |
| WorkflowRevisionSummaryItem | BaseModel | id: str, version: int, workspace_id: str, definition_hash: str | app/routes/workflow_draft_compare_contracts.py |
| WorkflowDraftSummaryItem | BaseModel | key: str, label: str, version: int | app/routes/workflow_draft_compare_contracts.py |
| WorkflowNodeChange | BaseModel | type: WorkflowChangeType, node_key: str, label: str, node_type: Literal['star... | app/routes/workflow_draft_compare_contracts.py |
| WorkflowEdgeChange | BaseModel | type: WorkflowEdgeChangeType, source: str, target: str, before_condition: str... | app/routes/workflow_draft_compare_contracts.py |
| WorkflowIntakeChange | BaseModel | type: WorkflowIntakeChangeType, mode_key: str, field_key: str | None, risk: W... | app/routes/workflow_draft_compare_contracts.py |
| WorkflowRiskFlag | BaseModel | code: str, severity: WorkflowRiskLevel, message: str | app/routes/workflow_draft_compare_contracts.py |
| WorkflowCompareSummary | BaseModel | risk_level: WorkflowRiskLevel, node_changes: list[WorkflowNodeChange], edge_c... | app/routes/workflow_draft_compare_contracts.py |
| WorkflowDraftCompareResponse | BaseModel | valid: bool, creates_revision: bool, base_revision: WorkflowRevisionSummaryIt... | app/routes/workflow_draft_compare_contracts.py |
| WorkflowMetadataChange | BaseModel | type: Literal['modified'], field: str, before_value: str | None, after_value:... | app/routes/workflow_draft_compare_metadata_contracts.py |
| WorkflowDraftStoreRequest | BaseModel | definition_yaml: str, base_generation: int | None | app/routes/workflow_draft_store_contracts.py |
| WorkflowDraftStoreResponse | BaseModel | definition_yaml: str | None, updated_at: str | None, definition_hash: str | N... | app/routes/workflow_draft_store_contracts.py |
| WorkflowDraftConflictCurrentDraft | BaseModel | definition_yaml: str | None, updated_at: str | None, definition_hash: str | N... | app/routes/workflow_draft_store_contracts.py |
| WorkflowDraftConflictDetail | BaseModel | message: str, base_generation: int, current_draft: WorkflowDraftConflictCurre... | app/routes/workflow_draft_store_contracts.py |
| WorkflowDraftConflictResponse | BaseModel | detail: WorkflowDraftConflictDetail | app/routes/workflow_draft_store_contracts.py |
| WorkflowNodeCodeResponse | BaseModel | origin: Literal['builtin', 'custom', 'none'], code: str, version: int | None,... | app/routes/workflow_node_code_contracts.py |
| WorkflowNodeCodeTemplateResponse | BaseModel | code: str | app/routes/workflow_node_code_contracts.py |
| WorkflowNodeCodeDraftRequest | BaseModel | code: str, change_note: str | None | app/routes/workflow_node_code_contracts.py |
| WorkflowNodeCodePublishRequest | BaseModel | expected_hash: str | app/routes/workflow_node_code_contracts.py |
| WorkflowNodeCodeVersionResponse | BaseModel | id: str, version: int, status: str, code: str, code_hash: str, created_by: st... | app/routes/workflow_node_code_contracts.py |
| WorkflowNodeCodeVersionSummary | BaseModel | id: str, version: int, status: str, code_hash: str, created_by: str, change_n... | app/routes/workflow_node_code_contracts.py |
| WorkflowNodeCodeVersionsResponse | BaseModel | versions: list[WorkflowNodeCodeVersionSummary] | app/routes/workflow_node_code_contracts.py |
| WorkflowNodeCodeRollbackRequest | BaseModel | version: int | app/routes/workflow_node_code_contracts.py |
| WorkflowNodeCodeArchiveResponse | BaseModel | archived: int | app/routes/workflow_node_code_contracts.py |
| WorkflowTerminalResponse | BaseModel | outcome: str | app/routes/workflow_node_contracts.py |
| WorkflowNodeExecutionResponse | BaseModel | provider: str, model: str, thinking: str, prompt: str, prompt_mode: str, runt... | app/routes/workflow_node_contracts.py |
| WorkflowNodeSkillResponse | BaseModel | key: str, ref: str | app/routes/workflow_node_contracts.py |
| WorkflowRunExpansionResponse | BaseModel | node: str, artifact: str | app/routes/workflow_node_contracts.py |
| WorkflowTextInputResponse | BaseModel | label: str, filename: str, template: str, run_expansion: WorkflowRunExpansion... | app/routes/workflow_node_contracts.py |
| WorkflowNodeResponse | BaseModel | key: str, label: str, capability: str, node_type: str, accepted_item_types: l... | app/routes/workflow_node_contracts.py |
| NodePromptPreviewRequest | BaseModel | node_key: str, definition_yaml: str | None | app/routes/workflow_node_prompt_contracts.py |
| NodePromptPreviewResponse | BaseModel | effective_prompt: str, platform_prompt: str, default_instructions: str, custo... | app/routes/workflow_node_prompt_contracts.py |
| NodePromptSaveRequest | BaseModel | node_key: str, prompt: str, prompt_mode: Literal['append', 'overwrite'] | None | app/routes/workflow_node_prompt_contracts.py |
| NodePromptSaveResponse | BaseModel | node_key: str, is_default: bool, prompt_mode: str, definition_yaml: str, upda... | app/routes/workflow_node_prompt_contracts.py |
| WorkflowRevisionSummary | BaseModel | id: str, workspace_id: str, version: int, status: str, definition_hash: str, ... | app/routes/workflow_revisions_contracts.py |
| WorkflowRevisionsResponse | BaseModel | revisions: list[WorkflowRevisionSummary] | app/routes/workflow_revisions_contracts.py |
| WorkflowDraftRequest | BaseModel | definition_yaml: str | app/routes/workflow_revisions_contracts.py |
| WorkflowDraftValidationResponse | BaseModel | valid: bool, errors: list[str], definition_hash: str | None | app/routes/workflow_revisions_contracts.py |
| ActiveWorkflowRevisionResponse | BaseModel | revision: WorkflowRevisionSummary, workflow: workflow_contracts.WorkflowDefin... | app/routes/workflow_revisions_contracts.py |
| WorkflowRevisionDetailResponse | BaseModel | revision: WorkflowRevisionSummary, workflow: workflow_contracts.WorkflowDefin... | app/routes/workflow_revisions_contracts.py |
| WorkflowRuntimeSaveRequest | BaseModel | definition_yaml: str | app/routes/workflow_runtime_contracts.py |
| RuntimeConfigVersionSummary | BaseModel | version: int, revision_id: str, changed_keys: list[str], created_by: str, cre... | app/routes/workflow_runtime_contracts.py |
| WorkflowRuntimeSaveResponse | BaseModel | revision: WorkflowRevisionSummary, runtime_version: RuntimeConfigVersionSumma... | app/routes/workflow_runtime_contracts.py |
| WorkflowRuntimeVersionsResponse | BaseModel | versions: list[RuntimeConfigVersionSummary] | app/routes/workflow_runtime_contracts.py |
| WorkflowRuntimeRollbackRequest | BaseModel | version: int | app/routes/workflow_runtime_contracts.py |
| CreateWorkspaceApiTokenRequest | BaseModel | label: str, ttl_hours: int | None | app/routes/workspace_api_token_contracts.py |
| WorkspaceApiTokenCreatedResponse | BaseModel | token_id: str, api_token: str, workspace_id: str, label: str | app/routes/workspace_api_token_contracts.py |
| WorkspaceApiTokenSummary | BaseModel | token_id: str, workspace_id: str, label: str, created_at: str, expires_at: st... | app/routes/workspace_api_token_contracts.py |
| ApiTokenRateLimit | BaseModel | requests_per_minute: int, burst: int | app/routes/workspace_api_token_contracts.py |
| WorkspaceApiTokensResponse | BaseModel | tokens: list[WorkspaceApiTokenSummary], rate_limit: ApiTokenRateLimit | app/routes/workspace_api_token_contracts.py |
| WorkspaceApiTokenRevokeResponse | BaseModel | token_id: str, revoked: bool | app/routes/workspace_api_token_contracts.py |
| WorkspaceRecord | BaseModel | id: str, name: str, description: str, resource_config_json: str, node_config_... | app/routes/workspace_contracts.py |
| NodeLimitRequest | BaseModel | node_key: str, concurrency_limit: int | app/routes/workspace_execution_contracts.py |
| WorkspaceExecutionConfigurationResponse | BaseModel | node_limits: list[NodeLimitEntry], migration_warnings: list[str], agent_capac... | app/routes/workspace_execution_contracts.py |
| WorkspaceAgentRouteEntry | BaseModel | node_key: str, node_label: str, capability: str, agent_id: str, agent_skill: ... | app/routes/workspace_execution_contracts.py |
| WorkspaceAgentRoutesResponse | BaseModel | routes: list[WorkspaceAgentRouteEntry] | app/routes/workspace_execution_contracts.py |
| WorkspaceAgentProvenanceEntry | BaseModel | node_key: str, node_label: str, agent_id: str, agent_version: int | None | app/routes/workspace_execution_contracts.py |
| WorkspaceAgentProvenanceResponse | BaseModel | nodes: list[WorkspaceAgentProvenanceEntry] | app/routes/workspace_execution_contracts.py |
| WorkspaceSettingsPayload | BaseModel | previewHidden: list[str] | app/routes/workspace_execution_contracts.py |
| WorkspaceConfigurationSettingsRequest | BaseModel | previewHidden: list[str] | None | app/routes/workspace_execution_contracts.py |
| WorkspaceConfigurationRequest | BaseModel | name: str | None, description: str | None, settings: WorkspaceConfigurationSe... | app/routes/workspace_execution_contracts.py |
| WorkspaceConfigurationResponse | BaseModel | workspace: WorkspaceRecord, settings: WorkspaceSettingsPayload, execution_con... | app/routes/workspace_execution_contracts.py |
| WorkspaceReleaseManifestUpdateRequest | BaseModel | artifact_names: list[str], expected_revision: int | app/routes/workspace_release_manifest_contracts.py |
| WorkspaceReleaseManifestRecord | BaseModel | workspace_id: str, revision: int, artifact_names: list[str], manifest_hash: s... | app/routes/workspace_release_manifest_contracts.py |
| WorkspaceReleaseManifestHistoryResponse | BaseModel | revisions: list[WorkspaceReleaseManifestRecord] | app/routes/workspace_release_manifest_contracts.py |
| WorkspaceReleaseManifestConflictDetail | BaseModel | message: str, expected_revision: int, current_manifest: WorkspaceReleaseManif... | app/routes/workspace_release_manifest_contracts.py |
| WorkspaceReleaseManifestConflictResponse | BaseModel | detail: WorkspaceReleaseManifestConflictDetail | app/routes/workspace_release_manifest_contracts.py |
| WorkspaceRuntimeModelsResponse | BaseModel | runtimes: dict[str, dict[str, list[str]]] | app/routes/workspace_runtime_models.py |
| WorkspaceSecretSetRequest | BaseModel | value: str | app/routes/workspace_secrets.py |
| WorkspaceSecretMetadata | BaseModel | name: str, created_at: str, updated_at: str | app/routes/workspace_secrets.py |
| WorkspaceSecretsResponse | BaseModel | secrets: list[WorkspaceSecretMetadata] | app/routes/workspace_secrets.py |
| WorkspaceSecretResponse | BaseModel | secret: WorkspaceSecretMetadata | app/routes/workspace_secrets.py |
| WorkspaceSecretDeleteResponse | BaseModel | deleted: str | app/routes/workspace_secrets.py |
| SharedMaterialSkillDrift | BaseModel | skill: str, status: DriftStatus | app/routes/workspace_shared_materials_contracts.py |
| SharedMaterialMapping | BaseModel | source: str, skills: list[SharedMaterialSkillDrift] | app/routes/workspace_shared_materials_contracts.py |
| SharedMaterialsMapView | BaseModel | version: int, materials: list[SharedMaterialMapping] | app/routes/workspace_shared_materials_contracts.py |
| SharedMaterialFileEntry | BaseModel | path: str, size: int, modified_at: str | app/routes/workspace_shared_materials_contracts.py |
| WorkspaceSharedMaterialsResponse | BaseModel | workspace_id: str, map: SharedMaterialsMapView | None, files: list[SharedMate... | app/routes/workspace_shared_materials_contracts.py |
| SharedMaterialFileContent | BaseModel | path: str, size: int, content: str, truncated: bool | app/routes/workspace_shared_materials_contracts.py |
| SharedMaterialsPropagateRequest | BaseModel | sources: list[str] | None | app/routes/workspace_shared_materials_propagate_contracts.py |
| SharedMaterialPropagateSkillResult | BaseModel | skill: str, status: PropagateStatus, tag: str | None, detail: str | None, syn... | app/routes/workspace_shared_materials_propagate_contracts.py |
| SharedMaterialsPropagateResponse | BaseModel | workspace_id: str, results: list[SharedMaterialPropagateSkillResult] | app/routes/workspace_shared_materials_propagate_contracts.py |
| JobDeleteResult | TypedDict | job_id: str, operation: str, status: str, reason_code: str | None, message: s... | app/services/job_deletion.py |
| LogEntry | TypedDict | type: str, title: str, detail: str, truncated: bool | app/services/job_log_renderer.py |
| JobOperationResult | TypedDict | job_id: str, operation: str, status: str, node_key: str | None, reason_code: ... | app/services/job_operation_error.py |
| CostBreakdown | BaseModel | currency: str, input: float, output: float, cache_read: float, total: float, ... | app/services/token_usage_pricing.py |
| JobPackageItemResult | TypedDict | job_id: str, status: str, reason_code: str | None, message: str | None | app/services/workspace_package_contracts.py |
| JobPackageResult | TypedDict | results: list[JobPackageItemResult], succeeded_count: int, failed_count: int,... | app/services/workspace_package_contracts.py |
| LockedSkill | BaseModel | repo: str, refs: dict[str, str] | app/skills/config.py |
| SkillsLock | BaseModel | version: str, resolved_at: str | None, skills: dict[str, LockedSkill] | app/skills/config.py |

<!-- END AUTO-GENERATED -->

## 接口契约与架构守护

- FastAPI 路由必须使用 Pydantic 响应模型，它们是 HTTP 接口的唯一事实来源。
- `scripts/export_openapi.py` 在不启动 Worker 的情况下导出 OpenAPI 模式。
- `frontend/src/generated/api.ts` 由 OpenAPI 模式生成，并通过 `npm run api:check` 做漂移检查；禁止手写重复的传输类型。
- `scripts/check_architecture.py` 在质量门禁中执行，负责约束模块边界与体积预算。
- 零引用导出检查（#732，knip/vulture 式）：`scripts/architecture/zero_reference_exports.py` 挡「删调用方漏删实现方」型死代码——backend 覆盖 `server/app` / `worker` / `shared` / `workspace_libs` / `workflow_nodes` 的公开模块级定义（装饰器注册面、`__init__.py` 再导出面豁免），frontend 覆盖 `frontend/src` 的具名导出（`export default` 与 `generated/` 豁免）；引用计数为全仓文本词元（yaml/docstring 提及即视为引用，保守方向），已知死符号带理由钉在 `config/architecture/zero-reference-exports-allowlist.json`（只降不升，删除后 stale 报错强制摘钉）。
- 源文件体积预算由 `config/architecture/architecture-budget-policy.yaml`（人工维护的策略）和
  `config/architecture/architecture-budgets.json`（机器维护的基线）共同治理。基线通过 ratchet 脚本更新：

  ```bash
  UV_CACHE_DIR=.uv-cache uv run python -m scripts.ratchet_architecture_budgets
  UV_CACHE_DIR=.uv-cache uv run python -m scripts.check_architecture
  ```

  ratchet 脚本不会提高 ceiling（`--rebase` / `--bump` 上抬通道已随 #209 移除）；
  `scripts/architecture/budget_monotonicity.py` 在 `check_architecture` 中按 git 锚点
  （HEAD / HEAD^）对照近期提交的基线与豁免冻结值，拒绝**已跟踪条目**的任何
  baseline ceiling 上抬——手工改 `architecture-budgets.json` 抬高数值同样会被拒绝。
  baseline 上抬的唯一合法通道是带 `remove_when` 的
  `architecture.file_budget` 豁免。#641 增长容忍带（`production.growth_allowance`，
  当前 15）：有效行可超过注册表 ceiling 15 行而不报错，用于吸收 prettier 80 列
  重排（实测 +5）与小型功能增长；带内超出不注册新条目、永不被 ratchet 吸收——
  与 buffer 的本质区别：buffer 是每次 ratchet 以 actual + buffer 重新灌满的可再生
  余量，allowance 是相对冻结天花板的一次性额度，文件收缩后由 staleness 检查
  自动回收。已有豁免的重签（#641）：重签 ceiling 在 floor + growth_allowance
  带内直接合法；超出带必须带 `expires: YYYY-MM-DD`（时间盒上抬），
  `scripts/check_invariants.py` 到期硬失败（续期须重新论证，否则收缩文件），
  `scripts/quality/exemptions.py` 同时校验日期格式与 ceiling 与实际行数的带内
  一致性。改名绕过已随 #236 加固：检测交给 git 自身的
  rename 相似度引擎（`git diff --find-renames`，含未提交改动），命中的新路径沿用
  旧路径地板——改名不再重置 ceiling，真正的全新文件首次登记
  （actual + buffer）不受约束（删旧建新的正常重构不会误判，因为只有 git 判定
  内容相似才配对）；深克隆缺锚点时硬失败，git 超时/仓库损坏会在错误中携带真实
  原因（不再是纯浅克隆猜测），逃生口 env
  `AGENT_LEGION_BUDGET_MONOTONICITY_SHALLOW=1`。本地要跑和 CI merge ref
  完全一致的判定时设 `AGENT_LEGION_BUDGET_BASE`（如 `origin/main`）：
  锚点由 HEAD/HEAD^ 变为 HEAD + 该 base ref，release-train opt-out 优先于
  该覆盖（CI 在 release/* → main 的 PR 与合并后 push 重跑时设
  `AGENT_LEGION_BUDGET_MONOTONICITY_RELEASE_TRAIN=1` 让锚点只看 HEAD，#249），
  base ref 无法解析硬失败（错误带 fetch 指引）。注意这三个锚点环境变量会被
  `tests/conftest.py` 在 pytest 会话启动时清除，需要它们的测试用 monkeypatch 自设。
  超出预算的文件必须拆分或回退。ceiling 按有效行数计
  （排除注释行、空行与 Python docstring 行（#610）——与代码混行的 docstring
  尾行仍计费，同尾注释纪律，实现见 `scripts/architecture/effective_lines.py`，`.sql` 的
  `--` 注释行同样排除），压缩注释
  对预算没有帮助。此外 production 文件有
  800 行绝对上限（`production.max_lines`，按原始行数计），豁免也不能突破；#293 起
  声明式产物 root 可覆盖绝对上限（`production.roots[].max_lines`）——`server/app/db`
  的 `.sql`（全量 replay schema，单文件是刻意设计，1200 raw）与 `worker/ui` 的
  `.js/.css`（原生无构建链单文件面，1000 raw）各设 root 级上限，ceiling 仍按有效行数
  单调棘轮。#1030 的 `production.per_file_ceiling_exempt_roots` 仅豁免逐文件 baseline
  完整性、effective-line ceiling 与 ratchet 生成；文件仍属 production inventory，root 未匹配
  任何 production 文件即配置错误，raw 绝对上限及非豁免 root 的 monotonic/growth-allowance
  行为不变。该 root 下禁止新增 `architecture.file_budget` 豁免；ratchet 会移除其中既有
  baseline，且不为新文件生成条目。当前唯一配置是 `server/app/db/migrations`：其中所有文件
  （包括 SQL）保留全局 800 raw 上限，非 migration 的 root 覆盖不变；冻结的历史 migration
  无需为兼容旧库升级而拆分或反复重签豁免。挂账超过 30 天的豁免由
  `scripts/check_exemption_age.py` 在 full gate 中告警（不阻断）。

### Agent Worker 协议响应形态（response model 豁免的依据）

两条 Agent Worker 协议端点按协议设计没有 JSON response model 可命名，
是 `architecture.route_response_model` 检查的长期豁免（锚定本节）：

- `POST /api/agent-executions/{execution_id}/result`（routes/agent_workers.py）：结果上报
  的确认按协议返回空 body 的 204 响应（`Response(status_code=204)`），无 JSON 可建模。
- `POST /api/agent-executions/{execution_id}/release-slot`（routes/agent_workers.py）：
  释放槽位的确认同样按协议返回空 204 响应，无 body。

同理，SSE 流端点（workspace / dashboard events、Studio chat `session_events`）返回
`text/event-stream` 的 `StreamingResponse`，也没有 JSON response model 可命名；路由以
`response_class=StreamingResponse` 声明响应形态。

### 批量 job 端点的选择解析与护栏（#1362）

批量端点（`jobs/batch-rerun`、`jobs/batch-rerun/preview`、`DELETE jobs/batch`、`jobs/batch-run-to`、
`jobs/batch-pause` / `batch-resume`、`jobs/batch-upgrade-workflow`、`jobs/package`、
`jobs/clear-packed`、`jobs/rerun-by-failure`）不再设单请求选择数上限。显式 id 保持直通；
批量预取（rerun 状态、节点状态、活跃租约、全行读取）继续按 `CHUNK_ROWS` 分块发 `IN` 查询。

大选择（> `AGENT_LEGION_BATCH_OPS_ASYNC_THRESHOLD`，默认 1000）受理 202 +
`job_batch_operations` 句柄。filter 与无选择 rerun-by-failure 在操作行冻结筛选参数及
keyset 上界，feeder 按 chunk 增量解析，不物化全量 id；在途执行负载由 workspace backlog
水位约束，误操作通过任务中心控制面止损。见 [batch-ops-async.md](batch-ops-async.md)。

### 节点 memo 的 rerun 与只读合同（#1697，schema v129）

`POST /jobs/{job_id}/nodes/{node_key}/rerun`、`jobs/batch-rerun` 与 `jobs/rerun-by-failure` 接受可选
`force_recompute`，省略或 null 都按 false；single 空 body 保持兼容。同步路由直接把命名参数交给
`JobRerunService`，202 分支把它与 category/strategy/from_node_key 等一并冻结进 operation params，feeder
按命名参数回放，实际重置闭包仍由 M180 服务决定，前端不推算同名产物收敛。

`POST /workspaces/{workspace_id}/jobs/batch-rerun/preview` 的每个 plan 可在非空时携带
`memoize_eligible_node_keys`：服务端按当前 mode/target 对每个 planned target 调用同一 `rerun_reset_closure`，
只读返回闭包内符合基本形状的 opt-in 节点，preview 的选择与 exclusions 必须与确认一致。UI 仅在该投影
非空时显示 force，加载/失败/空投影均隐藏；all-failures legacy 不请求 preview，保持 `[null, true]` 回调且无控件。

`JobNodeSummaryResponse` / `JobNodeResponse` 的可选 `memoize` 只表示符合基本形状的 code opt-in 声明，不承诺
运行支持。`NodeRunResponse.memo_reuse` 由既有 `node_memo_reuse_provenance` 读取并白名单投影，仅含 entry、
来源 Job/node_run/generation/fingerprint 与零 Worker/沙箱/业务 HTTP；`JobNodeResponse.memo_event` 是当前
代次的最新操作事件，包含 reason、公开计数、occurrence_count 和 first/last timestamps。`node_memo_events`
不承载调度状态，独立写入失败只降级日志，事务内写入由单独 savepoint 隔离；跨 Job/已删除来源只作纯文本
展示。store-failure 只在 `event.node_run_id === run.id` 时归属该 run 并展示 reason/age/count，历史或缺省 run id
不附着到当前成功 run。defer 仅在同 generation 没有 `started_at >= last_seen_at` 的 run 时保留未执行/等待展示；
后续 run 使该事件 superseded 并回退真实 running/completed 状态，不回退露出更早事件，也不改变 publication_unknown 或同 run
store-failure。miss/defer/publication_unknown/store-failure 不与 hit、缓存刷新成功或持久 defer 状态混用。所有前端
transport types 均由标准 OpenAPI 脚本生成。

### Job Label 目录、关联写入与筛选（#1676，DB-JOB-LABEL-001）

schema v123 在 v121 的 `job_labels(job_id, label, created_at)` 之后增加
`job_label_catalog(id, workspace_id, name, color, created_at, updated_at)` 与可空
`job_labels.label_id`。旧 `(job_id, label)` 主键和 `(label, job_id)` 索引保留，新增
`UNIQUE(job_id, label_id)` 与 `(label_id, job_id)` 索引。迁移按 workspace + 精确文本建立目录并
回填全部关联（包括 internal planning），不合并大小写或 NFC/NFD，不改关联行数、名称、Job 或
`created_at`；迁移结束断言无未回填存量行。目录名是显示权威，文本列继续作为精确筛选与回滚镜像。
固定调色板为 `blue/orange/green/purple/red/teal/pink/brown`，DB/API 只存 key。

目录 API 为 `GET/POST /workspaces/{workspace_id}/job-labels`、
`PATCH/DELETE /workspaces/{workspace_id}/job-labels/{label_id}`，单 Job 移除为
`DELETE /workspaces/{workspace_id}/jobs/{job_id}/labels/{label_id}`。目录读取返回 palette 和含 0
的 USER_VISIBLE `job_count`。DB 存储兼容 v121/v122 合法旧名称原文，包括 18 种非 Cc Unicode
空白形式及 whitespace-only 名称，只强制非空、1–80 code point、Cc 与 color 约束；迁移不 trim、
不归并旧名。新 create/rename 仍按 Python `str.isspace()` 的 29 码点完整 trim，空名拒绝，精确同名 409；
旧 stored 行只读显示原文，color-only 更新保留原文，显式 rename 才规范化。稳定 ID 不做隐式合并。
PATCH 改名在同一事务更新目录与全部文本镜像，
改色只改目录；两种操作都刷新实际关联的可见 Job 摘要。单 Job 移除保留目录，Workspace 删除移除
目录与全部关联但绝不删除 Job。

旧 `POST /workspaces/{workspace_id}/jobs/batch-add-label` 仍是同步小批量写面，不创建
`job_batch_operations`。请求含 1–500 个显式 `job_ids`，旧 `{label}` 与 `{label_id}` 二选一；按名称
新建可带 `color`，已有同名标签颜色不同则 409，关联添加绝不隐式改色。重复 id 去重后计入
`selected_count`，`extra=forbid`，不接受 `filter` / `exclude_ids` / `allMatching`。
`INSERT ... ON CONFLICT DO NOTHING RETURNING job_id` 决定 added，历史 NULL 关联被实际触碰时只补
身份；其余 legacy NULL 仅在读取时以确定性颜色回退。

所有标签写都在同一个 JobQueries 事务内先取 workspace advisory 锁，再以 `FOR SHARE` 重查
workspace、user 与 membership；viewer、nonmember、missing/disabled user 均 fail-closed。关联目标按
排序 id 以 `FOR KEY SHARE` 和 `USER_VISIBLE_JOB_CLAUSE` 校验，unknown、跨 workspace、internal
planning 统一 404 且零写入。所有校验先完成再统一应用，唯一约束仅作 409 后备，任一失败整事务
回滚。提交后才失效共享列表缓存并发送事件；no-op 无缓存或事件副作用。

snapshot 与既有批量 `JobFilterPayload` 共用 `JobListFilter.label`，仍以单个精确文本 `EXISTS`
筛选，不扩展 labels 数组或 OR；keyset 分页不放大行数。`label_counts` 忽略自身维度，
`label_colors` 提供同名颜色映射。snapshot、legacy list、detail 与 SSE patch 经同一批量投影保留
排序 `labels` 并新增 `label_details[{id,name,color}]`。实际目录 create/rename/recolor/delete 各记录
一次 workspace 级 `job_label_catalog_changed{type,workspace_id,revision}`，包括 0 关联变化；每个实际
受影响的可见 Job 记录 update，buffer compaction、overflow/resync 与 legacy manager 使用同一事件
语义。`JobServices` 向两个标签 service 注入同一个 DB-backed legacy revision 分配器，分配器用一把锁
覆盖发号与 publish，保证交替或并发写时 revision 唯一且发布顺序单调。GET 允许 viewer；写要求
editor/admin、full-session + CSRF，并拒绝 scoped identity；catalog GET 遵循 viewer/workspace 与
scoped binding 只读边界。

## Workflow 节点失败声明与重跑规划（#9，EXEC-FAILURE-POLICY-001）

可执行节点可声明以下可选字段；`start` 不执行，不产生失败策略：

```yaml
review:
  type: agent
  failure_default: business
  on_failure:
    business: rerun_upstream
    technical: rerun_self
    unknown: rerun_self
```

`failure_default` 接受 `technical | business | unknown`，空字符串或缺省表示不声明。
`on_failure` 的键限上述三类，值限 `rerun_self | rerun_upstream`。loader 拒绝未知类别、
策略及错误类型。两个字段随 revision 定义序列化，并在 intake 时冻结进
`jobs.workflow_definition_snapshot_json`；不需要新增数据库列或迁移。YAML echo、snapshot
round-trip 与 workflow response 保留声明。未声明字段在 `serialize_definition` 中省略，保持
既有 snapshot JSON 与 definition hash；旧 snapshot 缺字段时得到 `failure_default=''`、
`on_failure={}`，行为保持原样。

### 持久化分类优先级

lease finish 与 fail-without-lease 都在既有执行代次锁内读取**该 job 的冻结 snapshot**，
不得回读 active revision。分类顺序为：

1. 执行结果显式携带的系统 declared `failure_category/failure_detail`；
2. 既有规则表（`review_rejected`、technical、`output_invalid`、`source_missing` 等）及其
   detail；
3. 仅当规则结果为 `unknown` 时，应用冻结节点的 `failure_default`，保留规则原 detail
   （`unknown` 或 `execution_error`）；
4. 未声明 default 时保持 `unknown`。

`failure_default` 是独立的 `failure_default` 参数，不得塞进 `declared_category`，否则会
短路已知规则。非失败结果仍写空分类。节点 default 可将未知失败归入 business，从而被
`GET /workspaces/{id}/failed-node-runs?category=business` 查询；它不会伪造
`review_rejected` detail。

### auto 重跑与 preview

`strategy=auto` 对每个 latest failed node 分别解析
`node.on_failure[category]`，未声明时沿用旧映射：technical → self、business → upstream、
unknown → self。显式 `strategy=rerun_self|rerun_upstream` 覆盖全部节点声明；显式
`from_node_key` 仍只处理该节点或其下游的匹配失败，并覆盖策略目标。

`rerun_upstream` 使用显式边与产物隐式消费边的全部**直接 parents**；合成 `start` 不是可执行
重跑目标，因此没有可执行上游的根节点 rerun self。多失败节点分别求 targets 后按首次出现
顺序去重。每个 job 的 targets 与 busy/running/failed-upstream eligibility 全部在写前规划，
再沿用既有逐 target commit 与 stale 闭包，不引入半应用的解析状态。

`services/job_rerun/failure_plan.py` 是同步 execute 与 preview 的共同规划器；异步 feeder 经
同一个 `JobRerunService.rerun_by_failure_category` 进入该规划器。preview 请求在
`failure_category` 模式下可加 `strategy` 和 `from_node_key`，响应加法式返回：

```json
{
  "total_count": 1,
  "eligible_count": 1,
  "plans": [{"job_id": "job-1", "planned_targets": ["prepare"]}]
}
```

`planned_targets` 只含通过只读 eligibility 的目标，因此空列表对应不可重跑或无匹配失败；
它不代表已提交副作用。多上游 planned-target 的前端展示与确认在另行批准的 UI 原型阶段实现，
本后端阶段不改 UI 组件。

Quality Impact：分类持久化与多节点执行属高风险面。`EXEC-FAILURE-POLICY-001` 登记冻结
snapshot、分类优先级及 preview/execute 同源约束；未新增执行写面或数据库迁移。回归矩阵覆盖
loader 校验、旧 snapshot、lease/no-lease PostgreSQL、declared/已知规则/default 优先级、混合
策略、多上游、根节点、显式覆盖、busy/stale、preview/execute/feeder 同源性。Mutation 自检必须
证明：把 default 提前到已知规则之前会被测试捕获；让 preview 与 execute 使用不同 targets
也会被测试捕获。

## Runtime Architecture

### 后端

- `server.app.main:create_app(data_dir, start_worker)` 是 FastAPI 应用工厂，也是
  Host 进程唯一的组装根（composition root）：settings → DB 门面 → 一次性
  migration/seed → services → routers → 线程组在此一次接线。内建的顺序不变式：
  实例设置先于任何 service 读取从 DB hydrate；全部 workspace 启动即重置暂停；
  回收线程（sweeper / artifact GC / materials TTL）只在 `sweeper_enabled` 下启动、
  单副本持有（与 SingleReplicaProbe advisory lock 同规则，#277）；lifespan
  teardown 先释放 replica 锁、收割 studio chat 会话、停线程，最后才关 DB 连接池。
  `create_prod_app` 是 uvicorn 工厂，import 本模块保持无副作用。
- `server.app.executors.leases.ExecutorLeaseRepository` 是 AGENTS.md §6 点名的
  容量申请门面：service 一律经它 claim/finish/expire，不得直调
  `executors.code` / `.runtime` / `.contracts`。仓库是数据层毗邻组件（#187 设计
  豁免，可持 DSN）；写路径按域分置姊妹模块（`_lease_write_paths` 为主，
  `_lease_approval` / `_lease_config_failure` 各管审批停泊与无 lease 失败记录，
  均每次一连接一事务、冲突重试），事件广播只在事务提交后做（SSE 刷新失败不得
  回滚已成功的 claim）；`park_awaiting_approval` 是 EXEC-APPROVAL-001 侧门
  （审批门不占 lease 不写 node_run）。
- `server.app.auth.dependencies` 是用户态身份路由（会话 / scoped token）的鉴权
  注入点：两条凭证通道（Bearer 优先于 session cookie；scoped token 只走 Bearer，
  非环境态故豁免 CSRF）+ `get_current_user` 之上的 scope 格子——`require_user`
  （任意身份）、`require_admin`（角色 + 拒绝一切 scoped 身份：scoped token 继承
  签发者角色，不拒则 admin 签发的 token 可达全部 admin 端点）、
  `reject_studio_agent_scope`（生效面：scoped 身份一律不得生效，未知 scope 类型
  也不放行）、`require_studio_agent_scope`/`_workspace`（工具面 + 绑定 workspace
  校验）、`enforce_scoped_workspace_binding`（读面：绑定 token 只读自己的
  workspace）。不经此模块的面：Worker token 鉴权（`routes/agent_workers.py` 的
  `authorize_worker`）与 Studio MCP mount（ASGI 级 scoped-token 检查，Mount 绕过
  路由层依赖，STUDIO-AGENT-001）。显式 target 跨 workspace 只读与 pending-action 面是独立
  例外：`studio_agent_cross_workspace_tools` 不经过 home binding，每次按 target
  实时检查当前用户的 viewer membership；直接业务写仍不存在，editor/admin 只能经
  `studio_agent_action_requests` 落 pending intent，full-session confirm/cancel 才重查权限并复用业务
  service；五类创作 kind 由 schema v114 放行，Node Code request acceptance 由 v115 与版本行同事务持久化，v116 增加 entity 删除级联（STUDIO-AGENT-003/004，详见 studio-agent-cross-workspace-access.md）。legacy home 工具绑定不变；非 admin member 的无状态工具豁免按 HTTP 方法与路径共同判定，editor 仅可 `POST` workflow validate/compare 与 node-prompt 预览，同路径 `PUT node-prompt` 及其他写方法 fail-closed，不得修改草稿。
- `server.app.auth.workspace_access` 负责 generic/job 路由入口；两者在 API-scope
  与绑定裁决后共用 `dependencies.require_workspace_role`，但保留各自的 403/404
  防枚举形状。`server.app.auth.skill_access` 统一 skill key/绝对路径归属与 group
  写保护，只补充已鉴权 workspace 的对象归属，不是独立放行通道。
- `server.app.agent_broker.dispatch` 把就绪的 Agent 节点冻结为可 claim 单元：
  解析有效 `execution` 块 → 暂存输入 → 渲染命令 spec → 打包自包含 bundle。不变式：
  manifest 在 enqueue 冻结且只带白名单非敏感 config（CONFIG-MANIFEST-001）；
  presigned URL 只在 claim 时注入内存（D12，队列积压不会搁浅过期 URL）；普通 job
  从不 pin Agent 版本（只有 quality replay）；每 (job, node) 的活跃请求在暂存前
  短路；`cleanup_bundle_on_error` + `finally` 覆盖全部失败路径。
- `server.app.configuration.loader` 是 tracked split 配置文件的唯一读取方：
  规范 SPLIT 布局（只认 `owned_keys.CONFIG_FILE_KEYS` 声明的文件名，G4）与
  EXPLICIT 单文件布局在此解析；退役文件启动即 fail-fast（带迁移指引）；tracked
  配置保持无 secret（明文 secret 启动被拒，secret 只进 vault/env）；
  `owned_keys.py` 是「哪个文件拥有哪个顶层段」的权威。
- 当 `start_worker=True` 时，生命周期内启动 `WorkflowWorkerThread`：
  - `workflows.enabled` 已退役（#385/#389）：调度线程总是启动（API 面无门禁）；部署形态由实例设置 `code_capacity` 表达——0 = 纯控制面模式（本进程不组装本地执行栈，code 节点 100% 依赖远程 code Worker，`/api/health` 报在线 code Worker 数）。
  - 节点按类型分发：DB 中按 workspace 发布的 code 节点（EXEC-CODE-002/003；demo 的 code 节点以 `workflow_nodes/` 为 git 审阅种子源，主要经 `make import-demo` 发布进 demo workspace，绑定 demo workflow 的配置保存（`workspace_configuration._ensure_active_revision`）与启动时的 legacy global 行迁移（`demo_node_migration`）也会 seed-if-absent）优先派发远程 code Worker（在线且 payload 合格），否则回落本地 code 池（纯远程模式下无回落，任务挂起等待 Worker）；agent 节点（pi / velites runtime）经 broker 派发给 Worker；shard 节点的分片执行同样先远程后本地（#389）——分片身份随 kind='code' manifest 持久化，broker claim 事务经 `try_start_shard` 绑定 `node_shards` 行（单活跃请求索引自 schema v79 纳入分片身份（`coalesce(manifest_json->>'shard_index', -1)` 表达式索引，#401）——同一 shard 节点的多个分片可并发在飞，非 shard 节点的单活跃语义逐字保留；fan-out 受 `CodeStockGate.pass_budget`（`server/app/workflow_worker/code_stock.py`）单 pass 预算节流），分片输出以 `shard_output-<index>.json` 常规 expected_output 随结果归档回传（普通 `node.outputs` 不进 shard 的 expected_outputs，#401）。
  - code 节点的 capability 是字符串兼容标签：缺省或显式 `''` 统一为 `''`，null/非字符串拒绝，旧非空值原样保留，不参与 published identity、Worker admission 或路由。published node_code 的身份仍是 `(workspace_id, workflow_key, node_key)`，执行完整性是 `code_hash`；普通 job/rerun 取当前 published，quality replay 只取精确 frozen pin，legacy global 仅限精确 version+hash 的历史 replay，禁止 capability/global/active revision 新 fallback。新 capless revision 不能被旧 Host 读取，发布前必须先升级 Host，不能伪造非空值维持假兼容。
- 调度暂停是 **workspace 级**状态：每个 workspace 默认暂停，恢复经
  `POST /api/worker/resume?workspace_id=<id>`（或对应控制台开关）开始处理。
- 后端每次启动会把全部 workspace 重置为暂停（刻意设计，防失控自跑）；恢复调度走
  `scripts/resume-workspaces.sh`（必须在后端首次启动建表之后执行才生效）或在控制台手动恢复。
- 内置示例 workflow `education_video_problems_generation` 的节点序列
  （完整 DAG 定义见 `server/app/workflows/builtin_demo.py`）：

  1. `intake_knowledge_points` — code 节点，读取知识点目录并展开 job 输入
  2. `write_script` — agent 节点，生成教学视频脚本
  3. `review_script` — agent 节点，评审脚本
  4. `generate_questions` — agent 节点，生成练习题（与 `write_script` /
     `review_script` 并行，均依赖 `intake_knowledge_points`）
  5. `review_questions` — agent 节点，评审题目
  6. `publish_content` — code 节点，汇总产物为 `publish_payload.json`

- 任一 node 失败会把 Job 置为 `failed`，错误写入数据库与日志文件。
- 支持从任意 node 重跑；重跑会清除该 node 及下游所有 artifacts。
- `DELETE /api/jobs/{job_id}` 会级联删除 Job 记录、`node_runs`、本地 Job 目录与日志；删除服务还会快照 `job_artifacts` 清单行并删除对象存储副本（`server/app/services/job_deletion.py`）。事务内只删 DB 行，本地目录与日志在提交后才移入 `.trash` 清除，失败点终态与 `.trash` 的 TTL 回收见 [data-layout.md](../data-layout.md)「Job 删除与 `.trash`」（#958）。

### Job Intake 资源解析（resolve phase）

Intake 模式的候选解析由 `server/app/services/job_intake_registry.py` 的 `RESOLVERS` 声明式注册表决定，每个 `(entity, mode)` 对应一个 `ResolverSpec`（`phase` / `resource_key` / `handler`）。平台只内置 direct resolver（`phase=None`，不访问外部资源，按输入值直接 fan-out）；需要访问外部系统的解析一律下沉到 DAG 首节点执行期（节点 config + 实例级外部服务连接注入，见下文 Secrets Vault 的运行时解析），intake 本身不感知业务实体类型。

接入新内容类型只需两步：在 `RESOLVERS` 注册 resolver、为 DAG 首节点绑定 capability 并在其 `config_schema` 声明 `connection` 键（实例级外部服务连接 key）与业务参数。Intake 快照只冻结 `node_config` 与 `secret_ref`；声明 `runtime_mutable: true` 的运行开关键不受冻结约束，每次 dispatch 按同一解析链重取 workspace 覆盖并落 `node_runs.config_snapshot_json` 审计（CONFIG-RUNTIME-MUTABLE-001）。

### 节点配置可变性分类（#691）

节点配置值分两类，解析链都是「schema 默认 → 节点 `config` → workspace 覆盖」（workspace 覆盖优先级最高），区别只在**何时**求值：

| 类别 | 键 | 求值时机 | 改动生效范围 | 理由 |
| --- | --- | --- | --- | --- |
| 随 workflow 版本化（默认） | 普通 `config_schema` 业务键、`sandbox_network` | job intake 时冻结 | 只影响之后 intake 的新 job；节点 `config` 层的改动需发布新 revision | 影响产物正确性/可复现性；`sandbox_network` 是网络出站安全边界，放开必须走 revision 发布评审，不能用运行时开关给在飞 job 开网 |
| 运行时可调 | 声明 `runtime_mutable: true` 的业务键（运行开关）、保留执行键 `timeout_seconds` | 运行开关：每次 dispatch 现场重解析；`timeout_seconds`：见下方模型 | 尚未判定的执行即用新值；已开始的执行不变 | 纯运行开关或资源/弹性参数，不改变节点产出什么 |

`timeout_seconds` 模型（CONFIG-RUNTIME-TIMEOUT-001，实现 `server/app/services/runtime_reserved_config.py`，测试矩阵 `tests/services/test_runtime_timeout_matrix.py`）：

- 三层：L0 平台默认（agent 1800s / code 600s）；L1 job 所钉 revision 的节点 `config.timeout_seconds`（对该 job 不可变）；L2 workspace 覆盖——唯一可变层。
- 不可变部分在入队时冻结：远程请求的 manifest 携带 `timeout_base = {value, source} = resolve(L0, L1)`，claim 计算超时不需要读 revision 文档。base 只是中间值，不是判定。
- 每次执行只有**一个判定点**：本地 code 池 = Host dispatch；远程 agent/code = Worker claim（候选选取时的快照，写事务沿用、不重读、不加锁）。所有路径共用同一个纯函数 `effective = resolve_timeout(base, L2)`；判定后值固定，审计记录的恰好是判定的值与来源。claim 扫描在 SQL 里把 L2 投影成标量（`workspaces.node_config_json` 按 workspace 解析一次，键为 workspace id，即 manifest 的 `workflow_key`），整份文档不进候选行。
- L2 非法（合法 = 非 bool 的整数且 >= 1，与保留 schema 一致）时，**所有路径**都回落到 base，审计来源记为 `workspace_override_invalid`，并打一条结构化 warning（node key、workspace、原始值；同一组合只打一次）。任何路径都不再因非法超时覆盖让节点失败（#691 之前 dispatch 会让节点失败），intake 冻结同样忽略非法超时覆盖。
- 旧 Host 入队、manifest 里没有 `timeout_base` 的请求：以入队时的值为 base，来源 `enqueue_snapshot`。
- 审计：每次执行在 `node_runs.config_snapshot_json` 的 `_config_resolution` 元键下记录判定结果，远程请求在 claim 下发的 manifest 里另带同形的 `config_resolution` 键，形如 `{"timeout_seconds": {"value", "source"}}`，来源取 `platform_default` / `node_config` / `workspace_override` / `workspace_override_invalid` / `enqueue_snapshot`。
- 保留键 `timeout_seconds` / `sandbox_network` 仍不得在 `config_schema` 中重声明（loader 拒绝），也不能挂 `runtime_mutable` 标记；它们不进 `runtime_mutable_keys`（该集合会把节点整体排除出 inherit 继承）。intake 冻结快照仍记录 intake 时刻的超时，但执行不使用它；inherit 升级 diff 在比较节点定义 `config` 与冻结 config 段时剔除运行时可调分类的保留键（单一事实源 `runtime_reserved_config.RESERVED_KEY_MUTABILITY`，目前只有 `timeout_seconds`，#858），只改超时的 revision 升级不触发重跑，`sandbox_network` 照常参与比较。
- 执行路径全集（#869）：本地 code 池（普通节点与本地分片）统一经 `local_dispatch.decide_local_code_dispatch` 判定（超时 + 审计、业务 config、published 代码），远程 agent/code（含远程分片）入队带 `timeout_base`、claim 判定。构造 `ExecutionContext` / `AgentExecutionRequest` 的位置由 `tests/services/test_runtime_timeout_paths_guard.py` AST 扫描钉住：新路径须接判定函数并登记到矩阵路径表，否则测试失败。
- 生效时点（快照语义）：运行时可调键是**配置输入**，不是判定状态。每次求值在一个声明好的时点读取一次——Host dispatch 时，或 Worker 批量 claim 的候选选取阶段（只读连接）——写事务沿用该快照，不在锁下重读，也不对 `workspaces` 行加锁；在此之后提交的修改从下一次 dispatch / claim 起生效。与「先选候选、后在写事务内修改并提交」之间提交的修改效果上等同于晚于本次 claim 提交，不产生错误执行；在 claim 热路径上加锁消除这个窗口的代价（#690 锁序族）远大于收益。跨事务携带的身份、状态、执行代次、租约、容量等**判定状态**仍须在写事务内重新校验（AGENTS.md「多步变更」条）。

### 节点 execution 唯一 authoring 来源与 v105 兼容边界（#805）

- **严格写面**：agent 节点的 `execution.*` 是 runtime/provider/model/thinking 唯一 authoring 来源。strict YAML/mapping loader、草稿保存/发布、Studio-agent 建议与 Runtime 保存拒绝任何 workflow 根级 `execution` 键（包括 `{}` 与 null），错误携带逐节点物化指引；拒绝时不写行、不推进 draft generation，不提供 workspace/yaml/全局回落。
- **schema v105 迁移**：只处理 active revision 与有效 Studio draft，把旧默认的 runtime/provider/model/thinking 逐字段补到对应字段为空的 agent 节点；非空节点覆盖优先，code/start/approval 的 raw 内容不变，原本无 runtime 的 legacy agent 节点不发明默认值。archived revision、job/node_run、queued manifest 与 `workflow_runtime_config_versions` 历史行不改写。备份/report、active 的 definition_hash 重算（revision id/version、pins/provenance 不变）、有效 draft 更新与 generation bump 同事务且幂等；active 异常整次回滚，无法安全迁移的 draft 备份原文、保留 unresolved，不做半应用。
- **stored/frozen 兼容**：archived revision 与冻结 job snapshot 只经显式 stored-legacy loader 按旧规则物化，再进入无根级字段的新 Definition；严格 authoring 与 stored 读取不得共用宽松入口。v93 历史迁移重放旧 draft 时也必须显式走 legacy loader。该兼容只保旧数据冻结语义，不是新 dispatch 的默认值来源。
- **旧 queued manifest**：仅为升级前已入队、尚未领取的请求保留 current revision 节点值 → manifest `execution_defaults` → enqueue-frozen execution 的只读兼容链；新 dispatch 只允许节点值，不得复用该 fallback。quality replay 同样不得让原快照旧默认污染所选节点档案。
- **Runtime 历史**：新切片只含 `nodes`。回滚旧历史行时忽略其已退役的根级切片、应用其中已记录完整有效值的 `nodes`，目标不认识的新增节点保留现值；历史行与旧 `execution.*` changed-key 标签原样保留供审计，根级配置不复活。

### Runtime 通道：runtime 配置直存与版本化（M47）

Studio 分离改造把 workflow 编辑分成两条通道。**结构通道**（草稿 + 发布）：DAG、节点类型、`config`/`config_schema`、skill 绑定、节点 `execution.runtime`（换引擎）等结构性改动发布新 revision，在途 job 不受影响。**Runtime 通道**：agent 节点的 provider/model/thinking/prompt/prompt_mode/tools/requires_labels 直存生效——原地更新 active revision 的 definition_json（revision id/version 不变），不产生新 revision；`runtime` 键保持结构字段。

- 端点：`PATCH /workspaces/{id}/workflow-runtime`（body 为完整 definition YAML；结构判定与发布路径共用 `revision_structurally_changed`，结构有差异即 409 拒绝，须走草稿通道）、`GET .../workflow-runtime/versions`（版本历史：时间戳/操作者/变更键清单）、`POST .../workflow-runtime/rollback`（回滚 = 把目标版本的切片应用到当前结构后追加为新版本——目标版本不认识的新增节点保留现值，跨结构变更后结果不等于目标版本原文；历史行永不篡改）。
- 版本化（schema v102 `workflow_runtime_config_versions`）：每次有实际变更的保存（runtime 端点或草稿发布的 runtime-only 原地臂）在同一事务、同一 implementation-publication 锁下追加一条不可变版本行——每版本即审计行；无变更保存是 no-op。新版本的配置切片与 changed_keys 只含 `nodes.*`，diff 基线取锁内重读的 active 现内容，并发 runtime 保存在锁下串行；旧行及旧键名不改写。
- 解析链（EXEC-RUNTIME-DISPATCH-001）：新 dispatch 严格从 active revision 的节点 `execution.*` 解析，必填缺失即报错，版本表不是解析输入；claim 重解析仅对已入队请求保留 current revision 节点值 → manifest `execution_defaults` → enqueue-frozen execution 的只读兼容链，该 fallback 不是新 dispatch 的全局来源；在途 job 持 intake 冻结快照，快照语义不受 runtime 保存影响。
- 与「升级 workflow」的关系：already_current 判定按 revision id + definition_json 实际内容比对——runtime 保存不改 revision id 但改 definition_json，因此钉在同一 revision 上的既有 job 在 runtime 保存后**不**判 already_current，走既有升级路径把快照 re-pin 到新内容；正在执行的节点不受回追影响（其 manifest/快照在 dispatch/claim 时已冻结）。回滚同理等价于一次 runtime 保存。

### Workspace 发布清单（#120）

发布清单是 workspace 级、仅由通用 artifact 名称组成的发布范围声明，与节点 outputs 和 active workflow revision 分离；平台模型不包含业务参数。当前清单是最大 revision 的不可变行，未落行时表示隐式 revision 0 空清单。每次有效更新在 workspace 写锁内校验 `expected_revision` 后追加 revision，冲突返回当前清单；相同显式语义的保存不追加空历史。名称先过共享下载白名单，再归一为 canonical POSIX 形式（合法 `//`、`./` aliases 合并）并二次校验，最后去重排序，以 canonical JSON 的 SHA-256 作为 `manifest_hash`，供后续发布操作精确固定 revision/hash。不可变行另存内部 `optional_artifact_names_json`，只记录 v108 自动回填且未被当时 active revision 声明的通用文件；它不是 API 字段、不参与 hash，也不能把显式 output 或用户声明降为可选。PUT 始终写入空 optional 集合，因此对 backfill 清单做一次同名称 PUT 会追加“全部必需”的新 revision（hash 可保持不变），之后的同内容显式保存才是 no-op。

- API：`GET /workspaces/{id}/release-manifest` 读取当前清单，`PUT` 全量替换名称（新增与删除都通过下一次 PUT 表达），`GET .../release-manifest/revisions` 按 revision 倒序读取完整历史。读取允许 viewer/editor/admin，写入要求 editor/admin，并拒绝 Studio scoped token 直接产生副作用。
- schema v108 只为迁移时已经存在的 workspace 写入 revision 1：范围固定为旧打包的三项通用文件（`result.json`、`metadata.json`、`report.md`）加当时 active revision 的全部节点 outputs；无 active revision 时仅保留三项通用文件。只有未被当时 active revision 显式声明的三项通用文件进入 optional 集合并保留旧逐 job「存在则打包、缺失不阻塞」语义；active 显式 outputs（包括通用文件的合法 alias）全部必需，即使某个历史 job 的快照没有声明它。迁移后创建或修改 active revision 不会重算该行或 optional 集合，之后创建的 workspace 从空清单开始。存量输出若含 `../`、绝对路径、`runs/`、点前缀段或其他不可下载名称，v108 带 workspace/name 报错并整体回滚；须先人工修正 active revision 声明再升级，不静默排除或写入历史。正式升级路径是 pre-v108（当前发布线 v104）直接执行修正后的 v108；旧 v108 从未正式发布，内部 stacked/acceptance 数据库须重建或刷新，不新增事后按当前 active revision 反推历史 optional 集合的迁移。
- 数据库触发器拒绝历史行 UPDATE/DELETE；workspace 自身删除仍可级联清理其清单历史。service 只经 `WorkspaceReleaseManifestQueries` adjunct 使用 JobQueries 的 `read()` / `write()`，不接触 DSN 或事务原语。

### 不可变发布包（#120，schema v109）

每次 `POST /workspaces/{id}/jobs/package` 都在受理时展开并冻结具体 job IDs、release manifest revision/hash、各 job 的 frozen workflow revision 和精确 `(node_key, artifact_name, artifact_version, source_storage_key)`；同名跨节点多行不做 latest 决胜，逐 job 以 `ambiguous_artifact` 失败。package intent 插入前在同一事务内按全局 `job-mutation` 锁序复核源 jobs 与 artifact rows，upgrade/rerun 导致执行代次、revision、状态或清单行漂移时整体返回 409 并回滚，同一 idempotency key 可重试，不得冻结旧 revision 配新 artifact。`idempotency_key` 绑定包含操作人与原始选择的 `request_hash`，同键不同请求返回 409。可携带 `expected_release_manifest_revision/hash` 做乐观校验；未携带时只固定受理当时清单，不回读 active workflow 扩缩范围。同步与异步共用同一 package intent 和 build lease，异步 chunk/finalize 不再解析 live jobs 或当前清单，崩溃重放复用已登记 item/终态。v108 optional 通用文件仅在源不存在时跳过；已登记但对象不可读、hashless 无法核验、本地非 NotFound I/O 错误、歧义或 hash/size 不符仍按显式失败处理，不能借 optional 吞掉。

- 每个 item 的权威字节是 `release-packages/{workspace_id}/{package_id}/{item_id}/raw` 下的包自有 raw snapshot。raw/gzip 对象与 local-only legacy 文件都经流式读取、解压（如适用）、SHA256/size 核验后写入；上传后再 GET 复核，上传阶段的读取或校验失败同样执行补偿清理。每个 package job 的 snapshot HEAD、source staging、PUT、GET 与失败删除均在同一 per-package `FileLock` 内完成；stale successor 可先取得新 `build_token`，但必须等旧 attempt 离开锁后才能读写共享 key，因此旧 attempt 不会删除或覆盖 successor 对象，无法安全删除的残留仅由显式生命周期清理或年龄门禁 GC 处理。`content_hash` 与 `size_bytes` 始终描述解压后的 raw 字节，hashless legacy 源在 intake 先计算 raw hash，无法固定精确身份即失败。源 job 文件与 `job_artifacts` 只读，源 rerun 不改历史包。
- 包清单逐项记录 package/job/workflow revision/node/artifact/version/raw hash/raw size/entry path。新包的 job 目录从受理时冻结的标题生成：空标题回退完整 job ID，非法字符、跨平台保留名与 UTF-8 超长部分统一清洗；清洗、截断及大小写/末尾点空格等价碰撞按完整 job ID 的稳定短摘要后缀消歧，根目录 `manifest.json` 也计入冲突。目录只在 intake 分配并冻结进 `entry_path`，manifest、ZIP 重建和下载不重新读取标题或改写历史路径。单 job items all-or-nothing；required 产物缺失、歧义、hash 错、读取失败、源版本不可用都进入逐 job 结果。至少一个完整成功 job 才能得到 `ready_with_failures`（有失败项）或 `ready`（全成功），零成功为 `failed`，取消中的包不可下载或分享。重试通过 `POST .../packages/{package_id}/retry` 或 batch retry-failed 创建关联的新包，不改原包 hash；retry 按包冻结的 manifest id/revision/document/hash 精确回读不可变 optional 集合，缺失、身份不一致或 optional 形状/来源非法均在创建新 intent 前失败，不回读当前清单或静默重置 optional。
- `GET .../packages/{package_id}`、`/jobs`、`/items` 提供详情与 keyset 分页；`/download` 只从包自有 snapshots 重建 ZIP。ZIP 是可淘汰缓存，`package_manifest_hash` 与 DB jobs/items 才是发布身份，缓存删除后可重建并再次核对 raw hash/size。`release-package-{id}.zip` 不允许经 legacy filename 通道读取；每次 rebuild 使用同目录唯一临时文件并原子替换。per-package 跨进程 `FileLock` 覆盖初次 finalization 与 cache rebuild 的状态读取、生成/replace、building/token 与写后复核，以及 cancel/fail/delete 清理（含 operation 终态的 get/list 调和，调和统一经 builder 的 locked cancel/fail 后重读 package），锁文件保留不删；delete 等待时不得 replace，锁内重新验证可下载状态，失败 builder 不得删除其他 builder 的最终文件。仅最后一个 chunk 执行 finalize，并在 counts 与 advance 前把 ZIP 阶段的最终逐 job 结果同步到 operation results，三者同锁线性化；非 package completion 不查询 package 或获取包锁，immutable 缺 package ID 直接失败；immutable package 的 feeder failure 也在同一锁内重读最新 operation 后提交 failed，non-package 与 legacy/缺 package ID 仍直接失败收尾，completed 保留成功 output，cancelled 保持 cancel 清理；post-finalize 失败调和在锁内重读包绑定的最新 operation：advance 已提交 completed 时保留 ready/output/ZIP，replay 不重复构建，其余失败终态撤销 ready/share/download 并清 output/ZIP，ready 历史记录也按此调和；所有 immutable 下载解析无论 cache hit 还是 rebuild，都在同一包锁内先执行新鲜 operation 调和再返回字节，无 operation 的同步包保持原语义。cancel 获接受即清 output/ZIP 并压过 advance 前的 ready，operation completed 后重复 cancel 仅冲突、不改 ready。building/failed/cancelled 只能得到 404/409，绝不暴露 pre-final ZIP。锁定只阻止删除，权限沿用 workspace viewer 读、editor/admin 写，Studio scoped token 继续禁止直接副作用。
- 发布包以不可变 bigint `id` 作为稳定编号，`name` 仅是可变的当前显示元数据（#1683），沿用既有列与 v109 历史索引，不新增 schema。创建请求的 `name` 缺省或为 null 时保留 `批次 (N个任务)` 默认，显式空白保存空串；统一按 Unicode trim、最多 120 code points、拒绝 Cc/surrogate，不做 NFKC/casefold，重名合法。显式名称进入创建 `request_hash`，同 key 异名 409，同名重放只回读当前包而不会覆盖之后的 rename。同步响应与 202 `JobBatchOperationResponse` 均暴露可空 `package_id`；后者仅从 `params.package_id` 投影，retry-failed 尚未生成新包时保持 null，绝不回退到 `retry_of_package_id`。
- `GET .../packages` 支持可选 `q/limit/cursor` 并返回 `next_cursor`：`#十进制正整数` 在当前 workspace 内按 ID 精确查询（允许前导零；转换前先按去零后的十进制长度与字典序判定 bigint 上界，溢出返回精确查询空结果），其他非空文本按当前 `name` 子串查询，`%/_/\\` 按 LIKE 字面量 escape。分页统一 `created_at DESC,id DESC`，游标绑定原始 q 并包含 `(created_at,id)`， malformed 或换 q 复用均返回 400；既有 `list_workspace_packages()` 仍保持 Studio 所需的列表返回形状。现有 PATCH 将可选 name/locked 合成一条 workspace-scoped `UPDATE ... RETURNING`，同时推进 `updated_at` 并返回数据库实际行；rename/delete 竞争在未返回行时为 404，并发 rename 采用 last-write-wins。viewer 可读、editor/admin 可写，非成员 404，CSRF/scoped 防护不变。name 不进入 ZIP/Share manifest、内容 hash、对象 key、下载文件名、Share target generation、run digest/replay/lineage，不重写历史 ZIP，也不提供 renamed_by、名称审计历史或新增 SSE。
- v109 不回填 legacy ZIP 的 jobs/items/manifest/hash；legacy 详情保留旧 path 下载，`shareable=false`，不能走新 retry/share。升级前以 `params={}` 入队的 package operation 及其 retry-failed 保持旧 eligibility/ZIP 语义；只有这一历史空参数形态进入 legacy 兼容执行，新 dispatch 固定携带 `package_id`，空 release manifest 仍按 immutable 失败，不能经兼容旁路生成 legacy ZIP。历史列表响应携带 `kind`，历史对话框对 immutable 使用按 ID 下载，legacy 保持 filename 路由。`release_package_items.storage_key` 纳入对象 GC liveness，包删除后的单次使用 raw key 经年龄门禁与删除前反查回收。

### 跨 workspace 发布包 Share（#1548，schema v110）

`POST /workspaces/{source_id}/packages/{package_id}/shares` 只接受 ready/ready_with_failures 的不可变包，调用者必须具有源 workspace viewer 权限和目标 workspace editor/admin 权限，Studio scoped token 不能直接调用。请求以 `idempotency_key` 绑定源包 ID、精确 package manifest hash、目标 workspace 和操作者；同 key 同 fingerprint 重放返回同一 share，不同 fingerprint 返回 409。失败重试递增 generation 并使用全新目标 key；同 key 已 ready 的记录即使目标内容随后被删除也只返回原 receipt，不静默恢复，调用者以新 idempotency key 显式创建新 share。

- Share 只读 `release_package_items.storage_key` 指向的包自有 raw snapshot，以 HEAD 固定 source ETag，经 `CopySourceIfMatch`、目标 HEAD 与 ETag 条件 GET 核验 raw size/SHA256。对象 I/O 全部在 DB 事务外；Share 先复用 `ReleasePackageRecordService.reconcile` 按新鲜 operation 状态完成与下载相同的失败/取消调和，无 operation 的同步包保持原语义。目标 uploading material intents 先于复制/JSON PUT 落入事务，最终发布在一个事务内完成 hash 去重、ready materials、逐源 job 普通 bundle、普通 JSON manifest material、provenance 和 ready receipt。active-copying 在复制完成后、最终事务前取得与 cancel/fail/delete 及 feeder failed 状态写入相同的 per-package `FileLock`，再对源包 `FOR UPDATE` 复核 ready 状态与 manifest hash，并读取绑定 operation 的新鲜状态拒绝 failed/cancelled（与下载同一可用性合同）：cancel/delete 先提交则 Share 整体回滚补偿，Share 先提交则 cancel 等待，已 ready receipt 的重放不依赖源包继续存在。任何失败都不留下可消费的半成品 bundle，release 只删除仍未引用的本次目标对象；commit 确认丢失时 ready 引用会阻止误删。
- `package_shares` / `package_share_items` 固定源 workspace/package/job/workflow revision/node/artifact/version/hash 和各代次目标身份；源 package/job 不设 FK，源 rerun 或删除不影响目标。`material_provenances` 是通用 target-material provenance，以 `operation_id` 区分复用同一 material 的多次 Share，经 `GET /workspaces/{target_id}/materials/{material_id}/package-share-provenance` 反查源包与精确 artifact 版本，API 不暴露 source/target storage key、source ETag 或内部逐代次管理细节。
- 每个源 job 对应一个普通 `material_bundles` 清单，bundle members 是普通 materials，另有一份描述整次 share 的普通 JSON manifest material；它们沿用现有 Host/Worker 物化、删除保护和内容寻址缓存，不新增 run item 类型，也不复用 Shared Resource 表、grant 或权限模型。每个源 job 的 member 数在任何 staging/对象 I/O 前必须满足普通 `MAX_BUNDLE_MEMBERS=1000` 上限；material intent 的 DROP/ready INSERT/冲突与 reuse 复核在同一事务内集合化执行，DB round trips 不随 intent 数逐条增长。目标按 `(workspace_id, content_hash)` 去重时复用 ready identity 并追加 provenance，不重写既有 material。公共错误与失败 receipt 只含稳定码和安全描述，完整 storage key/ETag 仅留服务端日志；machine token 对 receipt/provenance GET 与其他非 intake GET 一样返回 404。

### 发布包 target 授权与撤回（#1664 第一阶段，schema v122）

`package_share_targets(source_workspace_id, source_package_id, workspace_id)` 是稳定的按目标授权记录，持单调 `generation` 与 active/revoked 管理状态。每条 Share 额外冻结 `target_id + target_generation`；`package_shares.status` 与复制 `generation` 仍只描述 copying/ready/failed 复制生命周期，与授权正交。revoke 推进 target 代次而不改历史 Share、ready receipt、已产生 job/lineage 或物理对象；显式新 idempotency key 的 Share 可重新激活并推进代次，旧 Share 的同 key ready/failed 重放均不恢复旧授权。多份历史 Share 回填后共享同一 target。

- `GET /workspaces/{source}/packages/{package}/share-targets` 提供源 viewer 管理读取，DTO 仅含本 target 的授权、包 manifest、latest-ready-immutable 标记与同 target 最新 Share 摘要，不含源 jobs、其他目标、storage key、ETag 或源物理占用。revoke 使用专用 lifecycle operation：`POST .../share-targets/{target}/revoke-operations` 创建 pending 确认，再 `POST .../share-target-operations/{operation}/confirm`。两步均要求 source editor/admin、full-session + CSRF，确认事务实时重查角色并校验 expected payload/version、expected generation、DB-clock TTL 和 confirmation key；成功、no-op 与同 key 重放共享不可变审计回执，冲突不推进 target。没有新增 scoped 权限或 MCP kind。
- Share claim 与发布按 input advisory → target row 的固定顺序加锁并复核 active generation；对象 I/O 继续全部在 DB 事务外。revoke 先于发布则发布回滚，发布先提交则 ready receipt 保留并随后撤权。
- 新 sync/async/expansion accept 以与 run item resolution 共用 canonical（strip）语义的 target material/bundle ID 判定 package-dependent 输入：独立既有材料不按 content hash 受撤权牵连；单输入的所有 active ready Share 为 OR，不同输入为 AND。generic sync/async 的 canonical candidates 是待检查输入而非已解析 dependency，即使 prequery freeze 为空也必须全部进入事务内 accept；expansion 的 active-manifest prequery 保持 fail-closed，进入 accept 后同样传递完整 candidates。prequery 组合 namespace 只用于候选查询，accept 在同一锁边界重新 resolve 并冻结完整、排序去重的 `(share_id,target_generation)` 集合，由事务内结果决定 dependency/freeze/digest/run id 和权威组合 namespace。无 Share 历史的独立输入得到空 freeze 并保持 legacy namespace 与全重复提交语义；run accept 在同一事务内用行锁记录 upsert 前 failed 状态，failed upsert 同步对齐 created_count，duplicate 按显式 was_failed 与 resolved freeze 分流而非 heal 是否返回行，sync/async 的 aligned/mismatch failed 均幂等自愈，成功独立 duplicate 保持 400；revoked-only 拒绝，交错后新 active Share 按新授权生成新 run；Shared Resource pins 保持独立键。每个 job chunk 插入前只复核 freeze 内的 pin，accept 后新增 Share 不 rescue 旧 accept。已插入 job、dispatch/claim/rerun 不回读 current 授权；quality replay 校验原 run 完整 freeze 与原 `input_json` 后继承，混合 run 中纯独立 material/ref job 无需 package membership，伪造或跨 run 输入仍 fail-closed。`ensure_lineage` 继续接受 revoked target 的 ready receipt。本阶段不实现 target/source delete 或物理 GC。

### 通用 run expansion 与 lineage（#1565，schema v111）

start entry 的 `run_expansion {node, artifact}` 将一份 package-share manifest material 的提交转为既有 `run_batches` 的内部 planning：内部 run/job 以同一 frozen revision/config/code 执行 `until_node`，读取精确 `run_items.json`，原 batch 进入 `awaiting_confirmation`，再由既有 `resume` 确认并按 500/chunk 创建真实 jobs。planning run 不出现在普通 runs 列表，planning/bundle/manifest 都不是新用户资源。

- 通用 descriptors 只包含 manifest 内的 `source_job_id` 和非敏感 `params`；平台不解析业务参数。确定性 client token 仅由 run id、item index、source job id 派生，dedup 继续执行同 token params 漂移检查。详见 [runs-async-mode.md](runs-async-mode.md) §7。
- `GET /workspaces/{id}/runs/{run_id}/items` 提供 position keyset 预览；`GET /workspaces/{id}/jobs/{job_id}/input-sources` 返回 source package/job/artifact/version/hash → target bundle/material/hash 与 params，绝不返回 storage key。两者只继承 workspace 读权限，scoped Studio token 没有新增直接副作用权限。
- Studio Agent 的 `run_create` 与 `run_expansion_resume` 是两条独立 pending intent：第一次 full-session confirm 才创建 planning，第二次 confirm 绑定 planning content hash + items_total 后才 resume。target preview/lineage 复用同一受限 DTO，source 标识不构成跨 workspace 二跳授权（STUDIO-AGENT-004）。
- `run_item_sources` 是不可变审计行；chunk 内 job commit 后在游标推进前补写/复验，崩溃重放经现有 dedup 与 `ON CONFLICT` 收敛。planning 瞬时存储故障按 `planning_not_before` 退避，malformed/hash 不符/未知 source job 确定性失败；pause/cancel 与 planning CAS 竞争不覆盖操作员意图。

## Database

- PostgreSQL 服务 Agent Legion workflow 与平台状态（当前版本见 `server/app/db/schema.py` 的 `SCHEMA_VERSION`）：
  - `workspaces` — Agent Legion workspace 定义（含 `node_config_json`（按 workflow 标识即 workspace id 分区；独立的 key 列已随 schema v91 退役，见 DB-WORKSPACE-KEY-BINDING-001）与 `preview_config_json`（v63，产物预览隐藏列表 `{"hidden": [...]}`，见 Job Detail 预览段）；`intake_config_json` 与 `default_agent_*` 三列已随 schema v64 退役 drop）。`default_entity` 已随 schema v113 退役：新 `/job-batches` 请求必须显式携带 `entity`（`question` / `knowledge` / `video`），省略、null 或空白返回带迁移指引的 422 且不创建 run/job；`postgres_schema.sql` 仅为 v62 历史升级链重放保留旧列，v113 独立 drop。已 queued payload 的冻结 entity 继续消费，历史 run/job input snapshots 不改写。`node_config_json` 里 schema 标记 `secret: true` 的字段只存 `{"secret_ref": "<name>"}` 引用，明文不落库（见下文 Secrets Vault）；旧 `resource_config_json`（resource binding）已在 v24 迁移为节点覆盖并清空
  - `workspace_secrets` — vault 加密存储的 workspace 密钥（Fernet 密文，`(workspace_id, name)` 唯一，v16 新增）
  - `external_connections` / `instance_secrets` / `connection_tokens` — 实例级外部服务连接：连接只存非敏感配置，敏感字段 Fernet 加密入 `instance_secrets`（`conn:<key>:<field>` 引用），鉴权 token 加密缓存在 `connection_tokens`（v34 新增，见下文外部服务连接段）
  - `runs`, `jobs`, `job_nodes`, `node_runs` — DAG job 相关表（`job_batches` 已随 schema v53 drop，由 `runs` 取代）
  - `job_label_catalog` / `job_labels` — Workspace 标签目录与 Job 关联（schema v121/v123）：目录持稳定 `id`、精确唯一 `(workspace_id, name)` 与固定调色板 color key；关联保留 `(job_id, label)` 主键、文本镜像和 `(label, job_id)` 索引，新增可空 `label_id`、`UNIQUE(job_id, label_id)` 与 `(label_id, job_id)` 索引。`job_id` 外键随 Job 删除级联；读写经 `jobs.workspace_id` 与 `USER_VISIBLE_JOB_CLAUSE` 限定，目录删除不删除 Job
  - `approval_decisions` — `type: approval` 人工审批门的 insert-only 审计表（schema v65，EXEC-APPROVAL-001；每 (job_id, node_key) 的最新行即当前决策，历史行重建评审轮次；v104 增加 `payload_json` 与 nullable `batch_id` / `batch_selection`，批量决策仍逐行写入且 actor 保持 `user:{id}`）
  - `materials` — 材料（单文件条目）元数据；`material_bundles` / `material_bundle_members` — bundle 文件夹条目的冻结引用式清单（schema v55）；`material_provenances` — 普通 material 的通用来源审计（schema v110，#1548）
  - `job_artifacts` — Job 产物清单（权威副本在实例对象存储，schema v54）
  - `workflow_revisions` — workflow 版本修订历史
  - `workflow_runtime_config_versions` — runtime 通道配置版本（schema v102，M47）：每次 runtime 保存追加一条不可变行（runtime 切片 + 变更键清单 + 操作者），审计与回滚来源；不参与 dispatch 解析链
  - `workspace_release_manifests` — workspace 发布清单的 append-only revision 历史（schema v108，#120）：canonical required artifact 名称数组与内容 hash、v108 自动回填通用文件的内部 optional 来源集合、操作者与时间戳；最大 revision 为当前值，无行时为隐式空 revision 0
  - `studio_publish_requests` — agent 发起的 workflow 发布握手（schema v76，#416：pending → superseded/confirmed/rejected/expired 状态机，agent 经 MCP 挂起、用户在 Studio 确认）
  - `ops_runtime_profile_samples` — 运行画像 L1 指标（schema v72，#359：ops-metrics 采样循环每分钟一行六段管线指标 + 瓶颈分类，retention 共用 `monitoring.retention_days`）
  - `run_job_status_counts` — run 级 job 状态计数快照（schema v73，#358：触发器维护，run 详情读取从 group-by 变 PK 点查）
  - `workspace_packages` — legacy ZIP 记录与不可变发布包 intent/状态/manifest hash（v109 扩列，不回填旧行）；`release_package_jobs` / `release_package_items` — 冻结的逐 job 结果与精确 raw artifact 身份，均不 FK 回源 job/artifact 清单；`package_shares` / `package_share_items` — 跨 workspace Share 的代次、目标身份与 receipt（schema v110，#1548）；`package_share_targets` / `package_share_lifecycle_operations` — 稳定 target 的授权代次与 full-session 撤权确认/审计（schema v122，#1664）
  - `run_item_sources` — 通用展开 lineage（schema v111，#1565）：run item/job → source package/job/artifact/version/hash → 普通 target bundle/material/hash 与 params 快照；job 删除级联清除，既有行禁止更新。`run_batches` 同版本只增加内部 planning 状态与退避列，不新增 RunPlan 表
- 初始化器在 PostgreSQL advisory lock 下按版本应用 schema。数据迁移经
  `MIGRATIONS` 注册表按版本有序应用（定义在 `server/app/db/migration_chain.py`，
  v87 及以后的条目在 `migration_chain_recent.py` 的 `RECENT_MIGRATIONS` 并拼接到其尾部；
  `migration_registry.py` 是对外 re-export 面，DB-SCHEMA-001）；`db/migrations/__init__.py` 的平铺 re-export 随版本每次
  +2 行，长期收敛方向是从注册表派生该导出。
- `JobQueries.connect()` 是上下文管理器（定义在 `ConnectionQueriesMixin`），确保 `conn.close()`；`read()`/`write()` 是 service 侧取连接的门面方法，workspace 侧查询由各 domain mixin 合并进统一的 `JobQueries`。门面构造参数 `path`（DSN）落私有属性 `_path`，公开只读出口是 `dsn_identity`（#187）。
- `JobDeletionService` 级联删除 Job 记录、`node_runs`、本地 Job 目录与日志；同时快照 `job_artifacts` 清单行并删除对象存储副本（`server/app/services/job_deletion.py`）。文件 I/O 不进删除事务：先提交后移动（`server/app/services/job_deletion_trash.py`，#958）。
- 存储路径以**相对 POSIX 路径**保存在 `settings.data_dir` 下（前缀为 `videos/`, `jobs/`, `logs/`, `packages/`），API 返回时投影为绝对路径。
- SQL 占位符约定：**新 SQL 一律写 psycopg 的 `%s`**，不要再写 SQLite 风格的 `?`。存量 `?` 由 `server/app/db/dialect.py` 盲替换为 `%s`，该层无法区分占位符与 Postgres JSON 的 `?`/`?|`/`?&` 操作符；`scripts/check_architecture.py` 的 SQL 占位符检查（基线 `config/architecture/sql-placeholders-baseline.json`）按 ratchet 方式只降不升，新文件出现任何 SQL `?` 即失败，改写存量后同步下调基线。
- 服务层数据边界（BOUNDARY-DATA-001）：`server/app/services/` 下的新服务**必须经 `JobQueries` 门面访问数据库**（范式见 `services/job_pause.py` 等 38+ 个 facade-only 服务）；裸 SQL 字面量、`server.app.db.transaction`/`connection` 直接 import 与 DSN 逃逸引用（`.path`/`.dsn_identity` 属性读及其 `getattr` 形式）由 `scripts/architecture/service_data_boundary.py` 检查冻结（基线 `config/architecture/service-data-boundary-baseline.json`，只降不升）。存量服务迁移到门面后手动（或重跑 ratchet）下调基线；新文件出现任一绕行即失败。门面的 DSN 属性 `.path` 已私有化为 `_path`（#187 第三步）：`dsn_identity` 是唯一公开只读访问器（字符串 DSN），合法消费者仅数据层自身与经设计豁免的数据层毗邻组件（lease 仓储、artifact store）。
- 边界基线的 git 锚点防线（#292）：基线自身也只降不升——`service_data_boundary_monotonicity.py` 按 HEAD/HEAD^ 双锚点对比已提交基线，**新增条目**（对已跟踪的 service 文件）与**三元组计数上抬**均被拒绝（对齐 file budget 的 budget_monotonicity 机制）；全新 service 文件的首次登记不受限（由无条目即失败的常规检查治理）。存量 56 条按服务子域分批收敛：迁移到 `JobQueries` 门面后重跑 ratchet 下调，直至条目清零、基线退役。浅克隆缺锚点硬失败（同 budget 侧 env 逃生口）；非 git 目录静默跳过。锚点覆盖与 budget 侧共用 `AGENT_LEGION_BUDGET_BASE`（HEAD^ 替换为该 base ref，本地复现 CI merge ref 判定）。

## New Subsystems

### Workflow Studio & Workflow Revisions

Workflow Studio 提供可视化 workflow 编辑能力，与版本修订历史集成。

- **Routes**: `routes/workflow_revisions.py`, `routes/workflow_draft_compare.py`
- **Services**: `services/workflow_drafts.py`, `services/workflow_draft_publish.py`, `services/workflow_revision_format.py`, `services/job_workflow_versions.py`, `services/job_workflow_upgrade.py`（issue #645 起升级支持 `mode: clean | inherit`——clean 为默认的全量重跑；inherit 按变更种子集 + 下游传播闭包判定（`services/job_workflow_upgrade_propagation.py`，702 重构）：局部种子（定义归一化哈希 `services/job_workflow_upgrade_diff.py`、冻结 config 段、入边 when 条件、排除规则 skill:latest（未证明——#1148 起 plan 阶段事务外解析当前 HEAD 与执行记录 commit 精确比对，证明一致才通过）/分片/审批门/runtime_mutable、实现身份）经三通道闭包传播——边通道（全部新图显式下游，严格传播：种子重跑即其下游全部重跑）+ 隐式消费边通道（#759：`inputs` 名的生产者→消费者边，loader 不要求显式边、调度器靠输入文件解锁，与显式边合并为一张邻接表 `workflows/workflow_consumption.py`；RMW 不自边、无生产者的外部 input 不产生边）+ 同名纯输出通道（对象键无 node 身份，同名生产者一起重跑）；实现身份以 `node_runs.agent_definition_hash`（schema v84，claim 时刻记录、retention 不清扫；请求行 fallback）对照当前 published，不可证明或漂移即重跑；继承节点的 `job_artifacts` 清单行原样保留，产物不可达时退化重跑）; `/api/agent-catalog` 返回已发布 Agent 定义投影（versioned_entities，只读历史）；Studio 编辑器不再从中取 runtime / tools（执行档案就在节点 `execution.runtime` 等字段上，EXEC-AGENT-PROFILE-001），只用它在节点未绑定 skill 时为技能文件预览 / prompt 预览按 capability 兜底取 skill，以及画布节点路由摘要（`useStudioDag` → `resolveStudioNodeRouting`）；provider/model/thinking 直接编辑各 agent 节点的 `execution.*`，没有继承层；可 claim 的选项来自 `GET /api/workspaces/{id}/runtime-models`（在线 Worker 声明聚合）
- **Agent material input (#1614)**: 直接连接 start 的 velites Agent 可在现有 YAML 声明 `material: true`，读取当前 job 的单个普通 material；声明随 revision/job snapshot 冻结，并参与 inherit 节点定义 hash。dispatch/claim 只冻结身份和实际 SHA-256，不持久化本地路径或 URL；Worker 协议 v9 的 claim 才注入 presigned 下载描述符。`inputs` / `input_artifacts`、结构化编辑器和传输类型均不新增材料副本或独立控件，YAML 编辑、保存/重载和只读 revision 复用现有面。
- **DB**: PostgreSQL `workflow_revisions` 表与版本化 schema 初始化
- **Frontend**: `pages/WorkflowStudioPage.tsx`, `features/workflowStudio/`

### Token Usage

Token Usage 收集并展示 agent 节点（pi / velites runtime）运行时的 token 消耗与成本。

- **Routes**: `routes/token_usage.py` (`/jobs/{job_id}/token-usage`, `/jobs/{job_id}/runs/{run_id}/token-usage`, `/workspaces/{workspace_id}/token-usage`)
- **Services**: `services/token_usage*.py`
- **Config**: 全局设置 `global_settings` 表（`token_usage` 文档：currency + pricing），经 `GET/PUT /api/admin/token-usage-pricing` 维护；不再走 yaml
- **Frontend**: `pages/TokenUsagePage.tsx`, `components/TokenUsage*.tsx`

### Configuration Package

`server/app/configuration/` 负责加载并校验按领域拆分的 YAML 配置。

- `loader.py`:  canonical split 布局已不含任何运行时配置文件（全部退役）；启动时从代码默认值 + env 覆盖合成配置，`config/app.yaml` / `config/workflow.yaml` / `config/agent_legion.yaml` 存在即报错（带迁移指引）。
- `owned_keys.py`: 登记退役文件名与迁移指引（`CONFIG_FILE_KEYS` 已为空——没有任何 split 文件再拥有顶层键）。

### Quality Replay 执行档案与历史 pin

- 新建 agent replay 只接受 `revision_id` / `use_draft`；自含节点缺省回放原快照档案，legacy（v93 内联前或未能内联）节点必须显式选择带自含执行档案的 revision 或 draft。新副本冻结 `node_profiles` pin，digest 中保留空的 `agent_versions` 成员以维持既有 run-id 与 reconstructed payload 形状，但不再存在非空 legacy pin 新写入口。
- **skill commit 级冻结（#322，EXEC-QUALITY-REPLAY-001）：**带 skill 的 replay 另在 `runs.frozen_pins_json` 写独立 `skill_commits[node_key] = {node_key, skill_key, skill_ref, skill_commit}`，不进入 run-id digest。缺省原 profile 只复用 `quality_sample_items.node_run_id` 精确指向的采样原完成执行完整 `skill_commit`，job/node/id 不匹配或该 run 非 completed 均不得退回同节点最新 completed run；旧记录只有 `ref@commit12` 时，仅在本地 git 对象库能唯一恢复完整 commit 时接受，缺失、冲突或歧义均在任何 replay/run/job 写入前 fail-closed，禁止回退当前 HEAD。选择 revision/draft 时冻结接受瞬间按该来源 ref 解析的 commit，绝不借用原 job commit；具体 ref 若尚未入锁，仅在这个选择路径按普通 first-pin 语义写入新锁项，原 profile replay 与后续 exact-commit enqueue 均不改锁。enqueue 校验 pin 的 node/key/ref 后按 40-hex commit 精确物化，manifest 保留原 `skill_ref` 与完整 `skill_commit`；普通 dispatch 的 latest=现场 HEAD、具体 ref=DB lock 语义不变。无 skill/code 节点不写此 pin，既有 replay/run 无需 DDL 或迁移。
- **迁移错误（#936）：**旧客户端在 create body 中发送 `agent_version`（包括 `null`）得到 422，并收到改用 `revision_id` / `use_draft` 的明确指引；legacy 节点未作选择得到 400。两种拒绝都发生在 `quality_replays` / `runs` / `jobs` / `agent_execution_requests` 任何新写之前，不会静默丢弃请求里的 pin。
- **pool 事务边界：**`create_replay` 先在只读事务取得 item/job/definition/node 后释放连接，resolver 的样本身份查询、revision/draft 读取与 git 解析均在不持有池连接的区段执行；`_reconcile_item_rows`、active guard 与 replay row insert 再进入同一个新写事务，防重复 replay 竞态且 pool max=1 不自等待。
- **历史兼容：**replay 读取响应的 `agent_id` / `agent_version`、请求行与 `node_runs` 身份镜像均保留。存量 run 的 `agent_versions` 由 `node_profile_pins` 只读解析，仍按精确 version + definition hash fail-closed 执行；broker enqueue、claim、stale/unclaimable sweep 与 Worker 失联 requeue/recovery 语义不变。versioned_entities 的 Agent 归档行、pre-v93 rerun/upgrade resolver 和只读 catalog 不变，无 DDL。

### Quality Subsystem

`scripts/quality/` 提供架构不变量与豁免注册表的加载与校验（治理工具，不在 server 运行时路径上）。

- `invariants.py`: 读取 `config/architecture/architecture-invariants.yaml` 并校验。
- `exemptions.py`: 读取 `config/architecture/architecture-exemptions.yaml` 并校验。
- 对应脚本：`scripts/check_invariants.py`。

### Job Detail 产物预览（issue #11）

- **raw 字节端点**（两条，`routes/job_artifact_raw.py` / `job_artifact_raw_nested.py`）：嵌套名走独立前缀 `GET /api/jobs/{job_id}/raw-artifacts/{artifact_name:path}`（与文本路由零撞形，#1178 codex 第 6 轮收口——贪婪后缀形态会把名为 `x/raw` 的产物文本 URL 按前缀名吞掉），根名兼容形态 `GET /api/jobs/{job_id}/artifacts/{artifact_name}/raw` 保留。两条均为 manifest-first（`open_raw_current`）：对象存储权威副本优先、本地 job_dir 只在无 manifest 行时使用（#1178 codex P2——远程 Worker 重跑后本地缓存可能滞后）；本地副本走 `FileResponse`（原生 Range，媒体可拖动进度条），对象存储走 64 KiB 分块 `StreamingResponse`（`BackgroundTask` 兜底关流）。**content-type 白名单即安全边界**：仅 image/video/audio/pdf 扩展名映射真实 media type 并 `inline` 渲染，其余（含 .html/.svg——同源渲染即脚本执行面）一律 `application/octet-stream` + `attachment` 强制下载。
- **文本端点**（`{artifact_name:path}`）遇本地二进制产物的 `UnicodeDecodeError` 按 404 降级（字节由 raw 端点负责），不冒泡 500。
- **workspace 级预览配置**：`preview_config_json` 存 `{"hidden": [<artifact name>, ...]}`；settings payload 键 `previewHidden`（默认 `[]` = 全部显示，工作流升级产生的新产物自动可见）。写路径两条：`PATCH /settings/preview` section（job 详情左栏勾选菜单，立即生效）与 `PUT /configuration` 全量保存（设置页 draft；缺省 `previewHidden` = 沿用已存值，旧客户端不抹勾选）。

### Secrets Vault

`server/app/services/vault.py` 提供按 workspace 隔离的凭证保管库（VAULT-SECRET-001）。

- **Routes**: `routes/workspace_secrets.py`（`GET/PUT/DELETE /workspaces/{workspace_id}/secrets[/{name}]`），write-only：GET 只返回 name 与时间戳元数据，任何响应都不含明文或密文。
- **Service**: `VaultService`（Fernet 加解密 + `workspace_secrets` 持久化，明文不跨越服务层边界落盘或出 API）与 `WorkspaceSecretsService`（API 门面）。
- **Master key**: env `AGENT_LEGION_VAULT_MASTER_KEY` / `AGENT_LEGION_VAULT_MASTER_KEY_FILE`（映射到 `vault.master_key` / `vault.master_key_file`）；缺 key 时 server 可启动，但 vault 写操作与 `secret_ref` 解析报错。
- **写入链**: 节点配置保存时，capability `config_schema` 标记 `secret: true` 的字段值转存 vault，节点覆盖只留 `{"secret_ref": "node:{workflow_key}:{node_key}:{field}"}`；settings payload 中 secret 字段只返回 `{"secret_set": bool}`。
- **运行时解析**: `resolve_secret_refs` 在 server 端把 `secret_ref` 解析为明文（仅内存；字符串明文透传为兼容窗口），消费点为 dispatch 执行注入；intake 冻结的是 `secret_ref` 而非明文；`job_logs` 脱敏并入 vault 明文。外部服务连接的消费同样在 dispatch 期：vault 解析之后经 `inject_connection_config`（`server/app/workflow_worker/dispatch_config.py`）按节点 `connection` 键把连接端点配置与缓存 token 注入节点 config（仅内存，不落库、不进 agent manifest）。

## Configuration Reference

运行时配置已全部从 split yaml 退役：`config/app.yaml` / `config/workflow.yaml` / `config/agent_legion.yaml` 存在即启动报错（带迁移指引，见 `server/app/configuration/owned_keys.py`）。有效配置 = 代码默认值 + env 覆盖 + DB 文档。

`config/app.yaml` 已整体退役：bootstrap/安全类键转 env-only，实例级可调配置迁入 DB：

- env-only：`database.url` → `AGENT_LEGION_DATABASE_URL`（唯一权威变量，G4；缺省 `postgresql://127.0.0.1:5432/agent_legion`）；`data_dir` → `AGENT_LEGION_DATA_DIR`（缺省 `data`）；`server.cors` → `AGENT_LEGION_CORS_ALLOW_ORIGINS`（逗号分隔）/ `AGENT_LEGION_CORS_ALLOW_CREDENTIALS`；`agent_workers.console_url` → `AGENT_LEGION_WORKER_CONSOLE_URL`（主控制台「打开 Worker 控制台」入口地址，随 `GET /api/agent-workers` 的 `console_url` 下发；部署拓扑而非运行时调优，不进实例设置文档，dev/prod 启动脚本按 Worker 端口注入，空串 = 不显示链接）；`agent_workers` 的全局 register token 已随 issue #35 退役（遗留的 `AGENT_LEGION_WORKER_REGISTER_TOKEN[_FILE]` 或 yaml `register_token[_file]` 会让启动直接报错）。
- DB 实例设置（`global_settings` 表 `instance` 文档，`GET/PUT /api/admin/instance-settings`，启动 hydration、重启生效，无运行期热更新）：`cleanup.log_retention_days` / `run_dir_retention_days` / `interval_seconds`（日志与运行目录清理策略）、`monitoring.sample_interval_seconds` / `retention_days`（资源监控采样间隔与保留天数）、`heartbeat_interval_seconds` / `lease_ttl_seconds` / `heartbeat_failure_threshold` / `sweeper_enabled` / `sweeper_interval_seconds`、`code_capacity`（本地兜底执行并发上限，0 = 纯控制面模式，#389）、`workflows.max_items_per_run`、`workflows.node_code_max_bytes`（节点代码体积上限，默认 64KB、`ge=1024`，#786 起实例设置管理，env `AGENT_LEGION_NODE_CODE_MAX_BYTES` 保留为默认值来源：实例设置 > env > 默认）、`agent_workers.max_archive_bytes` / `min_protocol_version` / `max_concurrent_result_commits`（result 提交削峰 gate，默认 16，0 = 关闭，#521）/ `result_commit_batching`（终态写组提交，默认开，False = 直连串行路径，#591）/ `artifact_spot_check_percent`（信任上报产物的抽检比例，默认 3，0 = 裸键全信任，100 = 全核验；`.gz` 引用永远全量核验不参与抽检，#356）、`agent_enqueue.workers`（默认 48，上限 256）/ `max_pending`（默认 1024）（Host 入队线程池，#509）、`result_unpack.workers`（result 解包进程池尺寸，0 = 自动 min(4, 核数)，上限 64；env `AGENT_LEGION_RESULT_UNPACK_WORKERS` 保留为覆盖通道，#554）、`result_validate.workers`（result 校验进程池尺寸，同 result_unpack 语义；env `AGENT_LEGION_RESULT_VALIDATE_WORKERS`，#569）、`agent_claim.worker_touch_interval_seconds`（claim/result 路径刷新 Worker 在线标记的节流间隔，默认 30s，0 = 逐次写恢复 0.7.5 行为，#561）。`csp_script_unsafe_inline`（文档 CSP 兼容模式，默认 false，#989）不进 Settings hydration：SPA 路由按响应经 5 秒缓存读取（`server/app/services/document_csp.py`），PUT 即失效缓存，无需重启。`openclaw` 块已随 openclaw runtime 一并退役（#75）：存量 DB 文档读取时整块剥离、写入返回 422，explicit 单文件配置里的残留块被忽略；`workflows.enabled` 已随 #385/#389 退役：存量文档读取时键级剥离（`workflows` 块的 `max_items_per_run` 活跃保留）。

env-only 段：`vault`（master key）与 `auth`（bootstrap admin 密码、workspace API token 请求限流桶参数）不属于任何 split 文件的 owned keys，只能经环境变量注入（`AGENT_LEGION_VAULT_MASTER_KEY[_FILE]`、`AGENT_LEGION_BOOTSTRAP_ADMIN_PASSWORD`、`AGENT_LEGION_API_TOKEN_RATE_LIMIT_PER_MINUTE` / `_BURST`，默认 60 / 20，#738）；写进 yaml 会触发 owned-key 校验报错。数据库 URL 同样由 env 治理：`AGENT_LEGION_DATABASE_URL` 为唯一权威变量（G4）。`AGENT_LEGION_MAX_BATCH_JOBS` 已随单请求选择上限退役，0.8.2 设置时仅打 deprecation warning、不影响行为（#1362）；`AGENT_LEGION_BATCH_OPS_ASYNC_THRESHOLD` 覆盖批量端点的同步快路径阈值（默认 1000，同读取语义，#946）：超过阈值的选择受理 202 + 任务句柄转后台 feeder 执行（[batch-ops-async.md](batch-ops-async.md)），线程池槽位不再被长请求占用。

Studio turn 时序同样是 env-only（#1153 A2）：`AGENT_LEGION_STUDIO_CHAT_PROMPT_TIMEOUT_SECONDS`（默认 3600，prompt 明确总时长）、`AGENT_LEGION_STUDIO_CHAT_CANCEL_GRACE_SECONDS`（默认 30，总超时或用户主动 cancel 后的宽限）、`AGENT_LEGION_STUDIO_CHAT_UNPROMPTED_IDLE_TIMEOUT_SECONDS`（默认 900，仅释放自发 turn 的 held gate，不杀引擎）、`AGENT_LEGION_STUDIO_CHAT_CLOSE_GRACE_SECONDS`（默认 5，close 第一段 join，kill 后第二段仍为 2x）。四键都要求有限正数，settings load fail-fast；显式 YAML 不是支持通道，也不新增 UI/routes/instance-settings schema。`StudioTimingConfig` 在 handle 创建时冻结注入，已有 handle 不 retroactively 改配置；无 env 时默认值与旧常量逐字一致。详见 [studio-chat-session-runtime.md](studio-chat-session-runtime.md)。

外部服务集成走实例级外部服务连接（SECURITY-EXTERNAL-CONNECTION-001），不经全局 yaml 段配置（全局 `cms:` / `asr:` 段已退役，写进任何 split yaml 会撞退役文件校验报错）：连接由 admin 在全局设置「外部服务连接」或 admin API（`GET/POST /api/admin/connections`、`PUT/DELETE /api/admin/connections/{key}`、`POST /api/admin/connections/{key}/test`、`GET /api/admin/connection-types`）维护，存 DB `external_connections`（只存非敏感配置）；敏感字段转入实例 vault（`instance_secrets`，Fernet 加密，连接配置里只留 `conn:<key>:<field>` 引用），鉴权换来的 token 加密缓存在 `connection_tokens`，过期在父连接行锁下单飞刷新（`server/app/services/connection_tokens.py`）。平台内置 `static_bearer` 与通用 `hmac_token`（HMAC 签名换 token）adapter（`server/app/services/connection_adapters.py` / `connection_adapter_hmac.py`）；业务专属鉴权协议随业务节点迁出，不再由平台携带。节点 config 只写 `connection: "<key>"` 引用连接 + 业务参数（出厂默认值声明在 capability 的 `config_schema`，沿「schema defaults → 节点 config → workspace 覆盖」链解析，Settings UI 可改）。env `CMS_*` / `AGENT_LEGION_CMS_TOKEN` 运行时通道已退役：升级后首次启动由 schema v34 迁移（`server/app/db/migrations/external_connections.py`）把 env 凭据与 workspace 节点旧配置收编进连接，此后 env 不再被读取。explicit 单文件配置里出现 `cms.token` / `cms.token_gen` 启动即报错（config 治理 G2）。

`config/workflow.yaml` 的 `executors` 段已随 executor 概念整体退役（P-0.5，schema v47 drop 定义/allocation 两表，EXEC-CODE-POOL-001）：非 Agent 路由节点一律进隐含 code 池，池容量 = 实例设置 `code_capacity`（#389 改述：本地兜底执行并发上限——远程 code Worker 在线时任务优先远程执行，此值只约束宿主本地回落的并发；0 = 纯控制面模式，本地执行栈不组装），lease 行写常量 `'code'`；节点级并发经 `workspace_node_limits` 声明（远程 code claim 同样按节点计数）。code 节点的可调参数只剩一个声明层——节点 `config_schema:` 块（随 revision 快照版本化），平台保留执行键 `timeout_seconds` / `sandbox_network` 自动合并进每个 code 路由节点的有效 schema。

**容量三层与纯控制面模式（#385/#386/#389）**：三层容量各管各的、无跨层开关——实例 `code_capacity`（宿主本地兜底执行并发上限，默认 16，同时是本地池大小与本地 lease 上限）→ Worker `max_code_concurrency`（远程 code 执行容量，各 Worker 自报、经 worker 控制台热更，agent-only Worker 默认 0；与实例 `code_capacity` 只是恰好同名、无关联）→ workspace `node_limits` / `agent_capacity`（节点 / workspace 级并发）。`code_capacity = 0` 时宿主不组装本地执行栈（CodeExecutor / ExecutionRuntime / 线程池都不建，velites 二进制依赖从该部署形态中消失），调度线程照常运行（pass 级早退含「无在线 code Worker」维度），code 节点与 shard 分片不回落本地。产品责任点：纯控制面 + 无在线 Worker = workflow 静默停摆（任务排队、无错误），配套健康信号为 `/api/health` 的 `workers` map 实时报告 `execution_mode=pure_remote` 与 `online_code_workers`（启动时为 0 打 WARNING 日志）。admin UI 标签为「本地执行并发上限（0 = 纯远程模式）」；扩容走 Worker 而非调大宿主本地池。退役的 `workflows.enabled` 总开关职责由 `code_capacity = 0` + `sweeper_enabled=False` 逃生舱承担；治理过程与历史调研见 [instance-settings-legacy-concepts-governance.md](instance-settings-legacy-concepts-governance.md)（历史设计记录）。

实例级运行时设置（`agent_workers` 限额、`workflows.max_items_per_run`、lease/heartbeat/sweeper 时序、`code_capacity`、`agent_enqueue` 与 `result_unpack` 容量旋钮、`agent_claim` 在线标记写入节流）不再出现在 yaml，见上文「DB 实例设置」。

token 用量计价已产品化：定价存于 `global_settings` 表（`token_usage` 文档），由 admin 在「全局设置」页（`GET/PUT /api/admin/token-usage-pricing`）维护，成本按每条 run 的 provider + model 匹配定价逐行计算；不再有任何 yaml 侧配置。

Agent 定义不再经 yaml 配置（`agents:` 段与 `workflows.pi` 块已在 schema v27 退役，出现在 yaml 中启动即报错）：AgentDefinition 存于 `versioned_entities` 表（schema v46 起 workspace 作用域，解析严格限定本 workspace、零全局兜底），`/api/agent-definitions`（`workspace_id` 查询参数）仅保留 list/get/versions 三个 GET 只读端点；六个人类写端点、`AgentService` 写方法与失效写契约已随 #936 删除；设置页自 #936 D1 起不再展示「历史 Agent 定义」区块，Studio 不再有 Agent 定义编辑入口。历史 `versioned_entities` 行、list/get/versions 三个人类 GET、scoped GET、MCP read、`GET /api/workspaces/{workspace_id}/agent-provenance`、revision provenance（`agent_profile_provenance`）与旧 job/replay 兼容读取均保留，这些历史只读 API 不在本次退役范围；热读路径经 `AgentService` 的短 TTL（5s）published 缓存。agent 节点的执行档案（runtime / tools / `requires_labels` / config_schema / 节点 skill 绑定）自 #440 P3（#935）起以节点为准（EXEC-AGENT-PROFILE-001），一律经 `server/app/services/agent_node_profile.py` 的 `resolve_agent_node_profile` 解析：节点自身 `execution.runtime` 发布必填，档案取节点自身字段，不要求 published Agent；#936 本片起所有 revision 发布（含绕过产品门禁的内部/test legacy publish）均不新增或改写 `workspace_node_routes`，只 prune 已删除或改 code 的节点，仍声明 agent 的节点保留既有 target，dispatch 把 runtime / labels 冻结进请求行（`profile_source='node'`，schema v92）；自含 agent 节点的 capability 自 #936 第一阶段起可省略或置空，loader 统一规范化为 `''`，仅作可选标签，不回填 node key、不作为路由或 claim 匹配依据，展示继续使用既有 node key/label；code 节点同样可省略或置空并统一为 `''`，null/非字符串拒绝、旧非空值保真；legacy agent 节点仍要求非空 capability，旧 resolver 继续按原值读取历史定义，归档行不改写；pure legacy candidate/route 对空节点 capability 或空 catalog 定义均返回未解析，不把两个空字符串配成有效路由，合法非空历史定义与 pin 行为不变；schema v93 已把存量 legacy agent 节点回填为自含档案，上述 AgentDefinition 目录转为只读历史（Studio/MCP 与人类写 API 已随 #936 删除），按 capability 解析 published AgentDefinition 的 legacy 路径（`resolve_agent_node_profile` 对未声明有效 runtime 的节点回落 capability 唯一的已发布 Agent）仍服务两类节点：回填前冻结的 job 快照里的 legacy 节点，以及 active revision 里 v93 未能内联、尚未补 runtime 的节点——后者的新 job 照旧按 capability 解析，直到该节点补齐 runtime 并发布新 revision（发布门禁拒绝无 runtime 的 agent 节点）。冻结 route 与当前 capability fallback 不等价时，legacy dispatch/job detail 仍沿 route target；目标归档或 capability drift 均 fail-closed，不改投当前候选。只有 route-less legacy 节点才使用现有唯一 capability fallback。本片不删除 routes 表、索引、只读 API 或任何读者。只填 `requires_labels` 不填 runtime 发布即报错。执行配置（provider/model/thinking）不含在 AgentDefinition 内，按严格链解析：节点 `execution.*` → 报错（workspace `default_agent_*` 已随 schema v64 退役，无 workflow/yaml/全局兜底）；thinking 可空（空 = runtime 决定）。旧数据的 v105 物化、stored/frozen 兼容与 Runtime 历史回滚边界见上文「节点 execution 唯一 authoring 来源与 v105 兼容边界」。生产与 E2E seed 不再写 AgentDefinition：fresh demo 与 main-flow E2E 只发布自含 revision，通用 importer 的旧 `agents[]` 只作为内联输入，verify 校验 active revision 的节点档案；历史 `versioned_entities` 行与旧 job/replay resolver 保留。legacy/replay/只读目录测试的 demo 历史行统一由 `tests/helpers/legacy_agent_definitions.py` 的 `seed_workspace_agent_definitions` 经通用 `VersionedEntityStore` 构造；其他定向历史夹具继续使用 `tests/helpers` 的 `save_agent_definition_draft` / `publish_agent_definition` / `replace_agent_catalog`。draft 使用 `AgentDefinition.model_dump()` 与 `definition_hash()`，publish 携带 expected hash CAS 并显式 reset published cache，归档保留不可变版本；夹具不复制人类写 API 的 id/capability 业务校验或 override prune，自含执行测试不再播种无效历史行。

历史 route 退役预检由 `scripts/agent_route_retirement_audit.py` 提供（#936/#440 M27-E，EXEC-AGENT-PROFILE-001）：`server/app/services/agent_route_retirement_audit.py` 在 JobQueries 的同一 repeatable-read 只读快照上覆盖全部仍可读 job snapshot、active unresolved revision、`agent_versions` pin 与 queued Agent-definition request，不以当前 active/draft 或目录可解析代替历史证明。只有 route 与唯一 published capability fallback 同目标（`equivalent`）或 route 行确实不存在且走唯一 fallback（`route_less_fallback`）且不破坏精确 pin/request 身份时不阻断；现存非 Agent、空 target、非法 kind 的 route 一律 `invalid_route` 并阻断，因为 enqueue 当前失败而删行后可能运行。drift、missing/unpublished/invalid target、pin mismatch、缺失/畸形 snapshot、空或歧义 capability 同样 fail-closed；stored/pin/request definition hash 在比较前均须为恰好 64 位小写 hex 的 canonical SHA-256，异常值即使相等也阻断且原值不进报告。CLI 有阻断项退出 1，只输出含标识/hash/状态/分类码的本地 JSON，不包含快照、manifest、配置或输入正文；复用 server-enforced read-only DSN 工厂，不运行 `init_db`、不写 SQL、不删数据、不做 DDL。

其他配置文件：

- Agent skill 是 skill root（`~/.agents/skills`，单一来源 `server/app/skills/skill_roots.py`）下的本地 in-place git 仓库（唯一模式，#322 起全局 skill_sources 注册表、远程 clone 通道与缓存缺失 re-clone 自愈均已退役；缓存缺失即报错并指引在 skill root 下创建）。节点 `skill.ref`：`latest`（空 ref 归一为它）= 跟随仓库 HEAD，每次 dispatch 现场解析、永不入锁；具体 tag = 首次 dispatch 把解析的 commit 冻结进 DB `global_settings` 的 `skill_lock` 文档（v2 多值：per-skill `{repo, refs: {ref → commit}}`，`repo` 仅审计），CLI `make skills-lock`（`uv run python -m server.app.skills.lock`）遍历锁内已有条目重解析 pinned refs。启动一次性迁移 `server/app/skills/skill_sources_retirement.py` 幂等删除残留的 `skill_sources` 文档（保留 `skill_lock`）；tracked `config/skills.yaml` / `config/skills.lock` 早已退役。
- 内置 workflow DAG 定义在 `server/app/workflows/builtin.py`（Python 常量，随代码走 git review；demo DAG 本体在 `builtin_demo.py`），节点声明 `type`；code 节点与自含 `agent` 节点的 capability 均可省略或为 `''`（null/非字符串拒绝），legacy agent 空值仍 fail-closed；自含 `agent` 节点可声明 `skill` 绑定（#76）与自含执行档案（`execution.runtime` / `requires_labels`，EXEC-AGENT-PROFILE-001），不声明 `runner` / `agent` / 命令模板；内置 DAG 架构 lint 与 loader 共用 `load_workflow_nodes_with_execution`，在 nodes-only 定义上判定自含 agent/code/legacy capability，避免两套声明规则漂移；schema v62 起创建 workspace 不再种子模板，demo workspace 由 `make import-demo`（`scripts/seed_demo.py`）提供，其 id 与 key 同为 `education_video_problems_generation`；四个 agent 节点分别显式声明 `execution.runtime: velites` 并保持自含；fresh seed 不写入 workflow 默认块或 Agent 历史行。workflow 没有全局注册表（schema v40 的 `workflow_catalog` 表已于 schema v50 退役，DB-WORKFLOW-CATALOG-001）：workflow 就是 workspace 内部的一份 DAG，权威定义是该 workspace 的 active revision（schema v50 起节点覆盖校验、settings schema、无快照 job 的定义回退、worker 扫描列表全部改读它）。schema v62（DB-WORKSPACE-KEY-BINDING-001）起 workspace id 即 workflow key：创建时显式填写、终身不可变（发布/对比草稿 key 与 id 不符即拒绝）；v62 迁移把存量 workspace 的 id 改成已绑定的 key，#211 M3（schema v91）删除了独立的 key 列，契约面的 `workflow_key` 字段、`workflows/{key}` 路径别名与不匹配守卫一并移除。
- worker 配置：`config/agent-worker.example.yaml` 已随 #323 退役；worker 唯一生效配置是状态副本 `data/agent-worker-service/worker.yaml`（控制台/API 驱动，Worker 侧独立加载，不经 server 的 owned-key 校验），docker/远程部署的可选 bootstrap 模板见 `deploy/worker.host.example.yaml` / `deploy/worker.remote.example.yaml`。
- `config/architecture/*`：架构不变量、豁免、源文件体积预算。

## Testing

- 测试位于 `tests/`，使用 pytest。
- `pyproject.toml` 配置 `pythonpath = ["."]`，支持 `server.app.db` 这类导入。
- 覆盖率阈值 `fail_under = 85`（`pyproject.toml`）。
- API 测试使用 `fastapi.testclient.TestClient`，`client` fixture 必须 `with TestClient(app) as c:`。

日常验证走分档 gate（`GATE_TIER=aff ./scripts/check-quick.sh` 等），测试分层、并行度与 postgres 测试库约定见 [local-quality-gates.md](local-quality-gates.md)；单跑相关测试用 `uv run pytest <files> -q`。

## Security Considerations

- 节点代码执行统一在 `velites sandbox wrap` OS 沙箱（seatbelt / bubblewrap）内进行，网络默认拒绝，文件系统默认只放行 job_dir、`/tmp` 与显式 allow-list；沙箱后端不可用时执行 fail-closed（EXEC-CODE-003）。
- velites `read_media`（#1603）是 opt-in 的本地单张 PNG/JPEG 输入：复用只读路径沙箱并限制真实解码、像素、原始/Base64、run 累计与含图请求体；模型必须在 Worker 本机 models.json 显式声明 `image-input`。图片字节只留在 provider 内存与实际请求体，事件、session、Host 日志/UI 与归档只含 media type、原始字节数、SHA-256 和安全相对路径，不含 Base64；Host/Worker 版本偏斜 fail-fast，详见 [velites-harness.md](velites-harness.md#read_media-的-hostworker-版本偏斜1603)。
- OpenClaw runtime 已退役（#75）：曾短暂经 runtime catalog adapter 接入（`openclaw agent --local --json`），因其 stdout 无流式事件与 token 计量整体移除；新 runtime 按同一 adapter 机制接入（见 [velites-harness.md 的接入指南](velites-harness.md#新增-agent-runtime-接入指南)）。
- PostgreSQL 与文件存储部署在受信网络内；业务 API 均需登录（cookie session 或 Bearer token，见 README 的「快速开始 / 登录」章节），uvicorn 默认绑定 127.0.0.1，启动脚本与 Makefile 均显式固定 `--host 127.0.0.1`。不要用 `--host 0.0.0.0` 把开发服务器暴露到局域网或任何不可信网络——暴露后任何通过鉴权的用户都可删除 job、下载产物、触发执行。
- Workspace 凭证经 vault 加密落库（`workspace_secrets`，Fernet），API 永不返回明文，配置与 intake 快照只存 `secret_ref`；实例级外部服务连接凭据与鉴权 token 同样 Fernet 加密落 `instance_secrets` / `connection_tokens`（实例 vault），只在 dispatch 注入与连接探测时于内存解析；master key 走 env / 文件注入，不进 DB、不进日志（VAULT-SECRET-001）。
- `data/` 已加入 `.gitignore`，禁止提交运行时数据或密钥。
