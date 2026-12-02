# Studio Agent 跨 workspace 只读访问

#1569 为 Studio Agent 增加显式 target workspace 的发现与只读观测面。它解决「home workspace 中的 agent 需要了解另一个 workspace」的场景，同时保留现有 home 绑定、草稿/Skill/local repo 写语义；本面不包含业务写 request、生产 UI、发布、执行或文件导出。

## 身份与授权

- 只有 `actor_scope=studio_agent` 的 scoped token 可以调用。anonymous 返回 401，full user/admin session 与 workspace API machine token 误用此 scoped-only 面均返回 403。
- run token 的 `scoped_workspace_id` 仍是 home，只作为发现结果中的 `home_workspace_id` 返回。legacy `/studio-agent/tools/workspaces/{workspace_id}/...` 路径继续执行 home 绑定，foreign home 调用仍是 403。
- 新 target 路由在通用 `secured()` 挂载之外。每次调用都先确认 target workspace 存在，再以当前 token 对应的用户实时调用 M59 共享的 `current_workspace_role(job_db, target_workspace_id, user)`；该 helper 不做 home binding，角色不缓存进 token 或 discovery 结果供后续授权复用。带 home binding 的 `may_read_studio_agent_workspace` 不用于此 target 面。
- 普通用户只发现其 member workspaces，`effective_role` 为当前 `viewer` / `editor`。全局 admin 与现有人工读面一致，可发现全部 workspace，`effective_role=admin`。admin 降级或成员撤权/降级在下一次请求立即生效。
- non-member target 与 unknown target 都返回 `404 {"detail":"Workspace not found"}`；target 路径中的 foreign job 与 unknown job 同样返回 404。含 NUL/控制字符的 target workspace ID 在首次 DB 查询前拒绝，node key 在委托前拒绝，job ID 与 compare 两侧复用 `is_plausible_job_id` 在委托前拒绝，均映射为本面 404，避免 psycopg DataError/500；合法历史 Unicode/空格/标点 ID 不新增格式限制，artifact-name 仍走现有 400 白名单。viewer/editor/admin 在本面获得相同的只读能力，不出现 target 写路由。

## API 与 MCP 工具

REST 前缀均为 `/api/studio-agent/tools`，MCP server 只薄转发并仍由后端鉴权：

| 读取 | REST 后缀 | MCP 工具 |
|---|---|---|
| 可访问 workspace | `GET /accessible-workspaces` | `list_accessible_workspaces()` |
| active workflow | `GET /target-workspaces/{target_workspace_id}/workflow/active` | `get_target_active_workflow(target_workspace_id)` |
| 节点代码 | `GET /target-workspaces/{target_workspace_id}/nodes/{node_key}/code` | `get_target_node_code(target_workspace_id, node_key)` |
| job 列表 | `GET /target-workspaces/{target_workspace_id}/jobs` | `list_target_jobs(target_workspace_id, ...)` |
| job 详情 | `GET /target-workspaces/{target_workspace_id}/jobs/{job_id}` | `get_target_job_detail(target_workspace_id, job_id)` |
| 节点日志 | `GET /target-workspaces/{target_workspace_id}/jobs/{job_id}/logs` | `get_target_node_logs(target_workspace_id, job_id, ...)` |
| 文本产物 | `GET /target-workspaces/{target_workspace_id}/jobs/{job_id}/artifacts/{artifact_name:path}` | `read_target_artifact(target_workspace_id, job_id, artifact_name)` |
| job 对比 | `GET /target-workspaces/{target_workspace_id}/jobs/compare` | `compare_target_jobs(target_workspace_id, job_id_a, job_id_b)` |

`target_workspace_id` 对所有 target 工具必传，不以 home、session context 或资源 ID 反推授权域。job compare 的两个 ID 必须属于同一个显式 target。

## 数据访问与响应边界

- `StudioAgentWorkspaceRoleQueriesMixin.list_studio_agent_workspace_roles` 用一次 workspace/member join 批量返回 discovery 所需的 id/name/member role，不逐 workspace 查询角色。service 只经 `JobQueries` 门面取数，不新增 SQL 或平行权限模型。
- workflow、node code 与 job 读取复用 `StudioAgentToolsService` / `StudioAgentJobToolsService`，包括现有 workspace/job 归属检查、日志限幅和 secret/path 消毒、产物文本限幅与对象存储归属防线。
- DTO 是显式 allowlist。target active-workflow 仅含 `state/revision/workflow`，不含 home authoring 的 `definition_yaml` 或 `workflow_key`，因此 vault `secret_ref` 与 secret config_schema 不会经不透明 YAML 字符串泄露；公开 DAG/节点结构保留。target job detail 仅含 `job/nodes/runs/artifacts`，不含 home 诊断面的 `suggested_actions`；响应元数据不含本地 path、run_dir、storage key、signed URL、secret 值或 input/config 快照。workflow 中的业务相对 artifact path 和 artifact/log 的用户内容仍按原读取语义返回，不能把内容本身当作授权元数据。
- 拒绝在 target guard 完成，未授权请求不会构造读服务，更不会产生 revision、draft、job、S3 或 local repo 副作用。

## Quality Impact

- `tests/routes/test_studio_agent_cross_workspace_reads.py` 覆盖批量发现、viewer/editor/admin/non-member、撤权/降级/禁用、bound-home 与 legacy 行为、真实 MCP→API 调用、IDOR、响应裁剪和拒绝零服务调用。
- `tests/routes/test_route_assembly.py` 钉住新面不挂通用 home guard；新 API 测试另钉住全部 target 路由只有 GET 且显式 target guard 存在。
- `tests/mcp_server/test_tool_names.py`、`test_router_contract.py`、`test_tools.py` 钉住注册清单、真实路由模板、工具数量和 async loopback 约束。
- 合并依赖中的 membership revocation 改动后，应重跑同一权限矩阵及 quick gate；独立对抗评审按 IDOR、confused deputy、撤权和敏感元数据四类攻击面复验。
