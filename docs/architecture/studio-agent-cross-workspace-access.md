# Studio Agent 跨 workspace 只读访问与定向创作

#1569 为 Studio Agent 增加显式 target workspace 的发现、只读观测面与 request → full-session 人工确认协议。它解决「home workspace 中的 agent 需要了解另一个 workspace，并按当前用户权限提出业务操作」的场景。scoped token 只能落 pending request；revision/package/material/bundle/share/run/job/S3/local repo 业务副作用只能由 full-session human confirm 触发。admin 的 home 绑定与草稿/Skill/local repo 写语义不变，普通 member 使用下述收窄边界。#1636 的显式 target 创作写入沿用同一 request 协议，scoped token 仍只能落 pending，不能经新工具直接写业务资源。

## 身份与授权

- 只有 `actor_scope=studio_agent` 的 scoped token 可以调用。anonymous 返回 401，full user/admin session 与 workspace API machine token 误用此 scoped-only 面均返回 403。
- run token 的 `scoped_workspace_id` 仍是 home，只作为发现结果中的 `home_workspace_id` 返回。legacy `/studio-agent/tools/workspaces/{workspace_id}/...` 路径继续执行 home 绑定，foreign home 调用仍是 403。
- 新 target 路由在通用 `secured()` 挂载之外。每次调用都先确认 target workspace 存在，再以当前 token 对应的用户实时调用 M59 共享的 `current_workspace_role(job_db, target_workspace_id, user)`；该 helper 不做 home binding，角色不缓存进 token 或 discovery 结果供后续授权复用。带 home binding 的 `may_read_studio_agent_workspace` 不用于此 target 面。
- 普通用户只发现其 member workspaces，`effective_role` 为当前 `viewer` / `editor`。全局 admin 与现有人工读面一致，可发现全部 workspace，`effective_role=admin`。admin 降级或成员撤权/降级在下一次请求立即生效。
- non-member target 与 unknown target 都返回 `404 {"detail":"Workspace not found"}`；target 路径中的 foreign job 与 unknown job 同样返回 404。含 NUL/控制字符的 target workspace ID 在首次 DB 查询前拒绝，node key 在委托前拒绝，job ID 与 compare 两侧复用 `is_plausible_job_id` 在委托前拒绝，均映射为本面 404，避免 psycopg DataError/500；合法历史 Unicode/空格/标点 ID 不新增格式限制，artifact-name 仍走现有 400 白名单。viewer/editor/admin 在只读面获得相同能力；target 写意图只能走 editor/admin 的 pending action-request，不存在 scoped 直接业务写路由。
- member 的 Studio chat 与 admin authoring 分离：viewer 只能读取自己的会话和 discovery，editor 可对话并创建 pending request；非 admin 的每个 session 请求都校验 `session.user_id`，列表也只返回当前发送者。legacy `chat-sessions/{session_id}/context` 与 `job-context` 也先检查 binding + 实时 membership，再要求 admin 或 session owner，non-owner 与 unknown 同形 404。legacy home draft/Skill/preview/publish-request 写路由对 member fail-closed，只保留读取与 editor 的无状态 `POST` validate/compare/node-prompt 预览；同路径 `PUT node-prompt` 写草稿不在豁免内，非 admin member 返回 403 且不得改变草稿。in-app MCP 调用层另挡 authoring 工具及 `output_path` / `files_path`，stdio 与 HTTP 共用的 `local_files` 层还在任何本地读写前实时重查 `/auth/me`，仅当前全局 admin 可继续，覆盖全部 output/files/code/html/file path 与 admin 降级后的遗留 token，不能只靠隐藏按钮或单一 transport wrapper。

## API 与 MCP 工具

REST 前缀均为 `/api/studio-agent/tools`，MCP server 只薄转发并仍由后端鉴权：

| 读取 | REST 后缀 | MCP 工具 |
|---|---|---|
| 可访问 workspace | `GET /accessible-workspaces` | `list_accessible_workspaces()` |
| active workflow | `GET /target-workspaces/{target_workspace_id}/workflow/active` | `get_target_active_workflow(target_workspace_id)` |
| workflow draft + base | `GET /target-workspaces/{target_workspace_id}/workflow/draft` | `get_target_workflow_draft(target_workspace_id)` |
| shared-material snapshot + base | `GET /target-workspaces/{target_workspace_id}/skills-shared` | `get_target_shared_materials(target_workspace_id)` |
| skill 内容 | `GET /target-workspaces/{target_workspace_id}/skills/{skill_key:path}` | `get_target_skill(target_workspace_id, skill_key, ref=None)` |
| 节点代码 | `GET /target-workspaces/{target_workspace_id}/nodes/{node_key}/code` | `get_target_node_code(target_workspace_id, node_key)` |
| job 列表 | `GET /target-workspaces/{target_workspace_id}/jobs` | `list_target_jobs(target_workspace_id, ...)` |
| job 详情 | `GET /target-workspaces/{target_workspace_id}/jobs/{job_id}` | `get_target_job_detail(target_workspace_id, job_id)` |
| 节点日志 | `GET /target-workspaces/{target_workspace_id}/jobs/{job_id}/logs` | `get_target_node_logs(target_workspace_id, job_id, ...)` |
| 文本产物 | `GET /target-workspaces/{target_workspace_id}/jobs/{job_id}/artifacts/{artifact_name:path}` | `read_target_artifact(target_workspace_id, job_id, artifact_name)` |
| job 对比 | `GET /target-workspaces/{target_workspace_id}/jobs/compare` | `compare_target_jobs(target_workspace_id, job_id_a, job_id_b)` |
| release manifest | `GET /target-workspaces/{target_workspace_id}/release-manifest[/revisions]` | `get_target_release_manifest` / `list_target_release_manifest_revisions` |
| release package | `GET /target-workspaces/{target_workspace_id}/packages/{package_id}[/jobs|/items]` | `get_target_release_package` / `list_target_release_package_jobs` / `list_target_release_package_items` |
| expansion preview | `GET /target-workspaces/{target_workspace_id}/runs/{run_id}/items` | `preview_target_run_expansion` |
| target-owned lineage | `GET /target-workspaces/{target_workspace_id}/jobs/{job_id}/input-sources` | `get_target_job_input_sources` |
| pending action request | `POST /target-workspaces/{target_workspace_id}/action-requests` | `request_release_manifest_update` / `request_release_package_create` / `request_package_share` / `request_run_create` / `request_run_expansion_resume`；#1636 另有 `request_workflow_draft_save` / `request_node_code_draft_save` / `request_node_prompt_save` / `request_skill_version_save` / `request_shared_materials_save` |
| request status | `GET /target-workspaces/{target_workspace_id}/action-requests/{request_id}` | `get_target_action_request` |

`target_workspace_id` 对所有 target 工具必传，不以 home、session context 或资源 ID 反推授权域。job compare 的两个 ID 必须属于同一个显式 target。request status 只允许发起人读取，避免其他成员通过 request ID 探测 payload。

## Action request 与 full-session 人工确认

- `POST .../action-requests` 的 `action` 是以 `kind` 判别的严格 union：`release_manifest_update`、`release_package_create`、`package_share_create`、`run_create`、`run_expansion_resume`，以及 schema v114 的 `workflow_draft_save`、`node_code_draft_save`、`node_prompt_save`、`skill_version_save`、`shared_materials_save`。各层均 `extra=forbid`；target 与规范化 action 一起计算 `payload_hash`，同 user/target/kind/key 同 payload 幂等，不同 payload/hash 409。TTL 为 60–86400 秒，默认 3600 秒。
- viewer 不能创建，editor/admin 只能落 `pending`。Share 的 target 是目标 workspace，创建与确认都要求 source viewer + target editor；其余 kind 要求 target editor。non-member/unknown target 继续同形 404。
- request 阶段只读检查当前 release manifest/package hash 或 expansion binding，不调用业务写 service，不产生 revision/package/material/bundle/share/run/job/S3/local repo 副作用。
- full-session `POST /api/studio-agent/action-requests/{request_id}/confirm|cancel` 独立挂载并拒绝一切 scoped identity；cookie mutation 仍要求 `x-agent-legion-request: 1`。confirm 携带 `expected_payload_hash`、`expected_version`、`confirmation_key`，按当前 human 重查角色与业务 hash/CAS 并记录 `confirmed_by`；cancel 只接受 pending。
- confirm 使用原子 `pending → confirming → confirmed` CAS、300 秒租约与 heartbeat。业务执行后的回执失败保留 confirming，过期后同 `confirmation_key` 可恢复；所有业务写都复用现有 service 和请求级稳定幂等身份，双 confirm 与崩溃恢复不得产生第二份效果。执行前校验失败回 pending，拒绝路径无业务副作用。
- `run_create` 第一次确认才走现有 run service；accept 时将请求级 `created_by` marker 与实际 run 在同一持久化边界落库，并以 `studio_agent_action_run_acceptances(request_id,run_id)` 保存每个 action 的独立 accepted identity；复用既有 batch 不覆盖旧 `created_by`，failed/cancelled 仅在 reset 真正成功后补关联；completed-depleted 在有效 reset 前不记录也不 confirmed。create/reset 的 CAS miss 会在同事务重读当前行，只有新建/活跃幂等接受或竞争方已完成有效 reset 且 target_spec 的 JSON 文档语义一致才建立关联（空白与键序不影响，内容或类型差异、malformed JSON 均拒绝）；仍 terminal/depleted 不得 confirmed。恢复时优先查 async batch 的本 request 关联/旧 marker，再查 sync run 的本 request 关联/旧 marker，多不同 run 继续 fail-closed，不因 shared-resource 选择变化创建第二 run。accepting 找不到实际接受身份时保持 `confirming` 并 fail-closed，绝不按 current pins 重算或重试。run expansion 仅创建内部 planning run/job。planning 完成后 Agent 可读分页 preview 与 target-owned lineage，第二请求 `run_expansion_resume` 必须绑定精确 `planning_artifact.content_hash` 和 `items_total`，第二次 full-session confirm 才调用 action 专用 `awaiting_confirmation → feeding` CAS；预检后被暂停的批次返回 409 并保持 confirming，不把普通解除暂停误记为第二道门成功。lineage 只是审计元数据，不授予 source workspace 二跳读取权限。
- `run_create` 的状态边界是 `pending → confirming（尚未 accepting）→ accepting（接受结果未知）→ accepted/confirmed`。正式 RunService accept 与 action preflight 共用 `run_submission.py` 准备链，覆盖 common submission、sync stored-item/text、candidate/dedup（普通与 shared-resource pins 命名空间）、async accept 前 storage/config、expansion share/manifest 与资源可用性。全重复和 same-token params drift 在 accepting 前拒绝；action 不物化 text，候选不完整时不伪造 dedup 结论，async feeder resolution 仍属 accept 后。确定 preflight 失败回 pending，可 retry/cancel 且业务集合无新增；action preflight 以 `record_intake=False` 运行，正式 accept 只计量一次。sync expansion 直接复用首次 preparation 调用 `RunExpansionService.accept`，不再经 `create_run_async` 嵌套第二次准备，pins 与 accepted identity 仍在正式 accept 重新冻结。
- confirm 显式划分 accepted-marker recover → 纯 preflight → `mark_studio_agent_action_accepting` → execute/resolve。marker 查询、歧义、mark_accepting 及 accepting 后的执行/存储/提交异常都保持 confirming，不得按 preflight 回滚；只有从未进入 accepting 的纯 preflight 失败才回 pending。只有实际 accepted marker 能恢复回执且恢复先于 preflight；未知身份和 async/sync marker 歧义均为 409，不可 cancel/retry，绝不按 current pins 重算。
- 既有非 `run_create` kind 同样先以保护阶段做 accepted recovery，再对未发现接受效果的请求执行独立 preflight：manifest 查 history，package/Share 查请求级幂等身份，resume 区分 awaiting 与 feeding。恢复读取、accepted 结果解析和既有效果下的幂等 execute/回执异常全部保持 confirming，只有从未进入接受的 preflight 失败回 pending。package/Share 的既有效果继续经原幂等 execute 恢复完整回执；Share 只有 ready 才能 confirmed，copying 保持 confirming，待 ready 或复制租约过期后安全接管，不能把进行中回执永久关闭。resume 的 awaiting 绑定失败可回 pending，feeding 按 accepted recovery 返回。
- action result 只含各类资源的 allowlisted 标识、hash 与状态（manifest/package/share/run 及五类创作回执），不返回本地 path、storage key、signed URL、secret descriptor 或内部 planning spec。

## 定向创作写入（#1636，schema v114）

- 五类 action 都把显式 target、kind、canonical payload 与资源真实 base 纳入 SHA-256 身份。Workflow 与 Prompt 使用 `expected_base_generation`；代码草稿使用 `expected_draft_hash`（空值明确断言无草稿）；Skill 使用 `expected_head` 与调用方 `new_tag`；共享材料使用完整可写快照的 `expected_snapshot_hash`。不存在跨资源的统一版本字段。
- 新增 kind 的 confirm/replay/cancel 除实时 target editor 外还要求 `requested_by == 当前用户`；旧 release/Share/Run kind 不追加这项 owner-only 变更。confirmed 的同 hash/key 合法回放恢复原回执并跳过 pending-only base preflight；wrong owner、撤权/降级、hash/key 错误均在执行前拒绝且不新增效果。
- 首次确认在 preflight 后写入现有 `accepting` 标记，再调用各领域 service。execute 内由 CAS/tag 明确证明的零效果冲突，以及现有 Skill 服务已完成回滚的校验失败，回 pending；recovery、标记与回执冲突不回滚。恢复时 base 未动可安全继续；能识别本请求效果或完整批准结果时恢复原回执；出现第三种状态保持 confirming/409，不按新 base 重放。Skill commit 带 request trailer 并以 tag 恢复，代码草稿用现有 `created_by`，Workflow/Prompt 受 generation CAS，材料在原 staged-swap 锁内复查快照。
- `save_node_prompt(expected_base_generation=...)` 对调用方冻结值做断言并原样传给草稿 CAS；不会用执行时新读到的 generation 替代。节点代码的 draft hash 谓词在 `versioned_entities` 同一 UPDATE 中判定，空草稿上的并发创建由既有唯一版本约束收敛为一个赢家。
- 这些 action 不发布 Workflow/代码、不创建 run/job、不自动传播共享材料、不 relock。Skill 只创建目标本地 commit/tag：pinned lock 不变，`latest`/空 ref 节点后续 dispatch 按既有语义读取新 HEAD。

## 数据访问与响应边界

- `StudioAgentWorkspaceRoleQueriesMixin.list_studio_agent_workspace_roles` 用一次 workspace/member join 批量返回 discovery 所需的 id/name/member role，不逐 workspace 查询角色。service 只经 `JobQueries` 门面取数，不新增 SQL 或平行权限模型。
- node code 与 job 读取复用 `StudioAgentToolsService` / `StudioAgentJobToolsService`，包括现有 workspace/job 归属检查、日志限幅和 secret/path 消毒、产物文本限幅与对象存储归属防线。target active workflow 由 `StudioAgentTargetWorkflowReads` 经 `JobQueries` 读取 stored revision，在 `json.loads` 产生的副本上先清理敏感 schema/config，再交给 loader；YAML 与结构化响应从同一脱敏 definition 生成。此兼容读取不修改 stored revision，也不放宽新 authoring/publish 的 secret-default 禁止规则。target draft 读取复用同一节点脱敏器并保留原子 generation/base；无法安全解析的草稿失败关闭，不回退到含 secret 的原文，脱敏 marker 不能当作 vault 引用写回。target skill 复用 `SkillCatalogService.detail` 的展示读取与 `require_skill_key_in_workspace` 的 key 所有权检查；service 的数据库访问仍只经 `JobQueries` 门面。
- DTO 是显式 allowlist。target active-workflow 含 `state/revision/workflow/definition_yaml`，不含 `workflow_key`；`definition_yaml` 与结构化节点都携带发布内容中的 `config/config_schema`，普通连接 key、`timeout_seconds` 等业务配置可读。schema 标记为 `secret` 或 `secret_ref` 的配置值（包括字符串引用名）以及 config 中任何 `secret_ref` marker 统一替换为 `{"secret_set": bool}`，YAML 与结构化响应一致。掩码由 `mask_node_config_secrets` 统一生成，home workspace settings 复用同一 helper；home authoring YAML 保持原有可编辑原文契约。schema 上的 `secret` / `secret_ref` 布尔声明保留，但为防历史 revision 泄露，这两类属性的 `default` 与 `enum` 值一律删除。该 YAML 是脱敏读取视图，不能把 marker 当作 vault 引用或秘密值复制。
- target skill 只接受显式 target + skill key + 可选 tag `ref`，复用 `SkillDetailResponse`；target-owned key 必须属于该 target，其他 workspace-owned key 继续按既有规则隐藏为 404，group skill 仍是共享只读面。没有直接 target validate/save-version 或 `for_edit` / `output_path` 通道；本地版本只能经 #1636 的 pending action + full-session confirm，editor 也不获得写权限；legacy home `get_skill` 的 403 binding 与 home 写工具不变。
- target、legacy home 与人工 catalog 的 skill key/ref 共用控制字符前置校验，NUL、换行、其他 C0 与 DEL 在 ownership DB、repo path 解析或 git 之前以既有无效/404 语义拒绝；合法编码分隔符、带 `/` 或 Unicode 的 tag 不新增限制。raw absolute-path 的 `/skills/validate` / `/skills/tags` 复用同一谓词，保留结构化校验失败/空 tag 列表响应。
- target job detail 仅含 `job/nodes/runs/artifacts`，不含 home 诊断面的 `suggested_actions`；响应元数据不含本地 path、run_dir、storage key、signed URL、secret 值或 input/config 快照。workflow 中的业务相对 artifact path 和 artifact/log 的用户内容仍按原读取语义返回，不能把内容本身当作授权元数据。
- 拒绝在 target guard 完成，未授权请求不会构造读服务，更不会产生 revision、draft、job、S3 或 local repo 副作用。target skill 的未注册写路径同样返回 404，不能借 method 差异探测资源。

## 生产 UI 与 full-session 读面

- admin 继续进入完整 Workflow Studio；member 在同一 `/workspaces/{id}/workflow-studio` 路由进入独立 Studio Agent 对话页，没有 Home 画布、草稿应用或发布入口。「Workspace 权限」tab 在 Dock 内容区直接展示 Home/Target 与实时 `effective_role`，viewer 只能读取，editor/admin 只能把 Share/Run 意图填入对话，由 Agent 创建 pending request；不再有独立 Workspace drawer/overlay。
- full-session UI 只读 BFF 挂在 `/api/workspaces/{home}/studio-chat/`：`accessible-workspaces`、`target-workspaces/{target}/workflow/active`、`action-requests/{request}` 与 `target-workspaces/{target}/runs/{run}/items`。它复用同一角色和 request-owner 校验，并拒绝 scoped identity；浏览器不持有 Agent token。confirm/cancel 仍直接调用 M61 独立 full-session 路由。
- 工具输出只作为 request 发现线索，首次 full-session BFF 成功前 confirm/cancel 均禁用；成功后以 BFF 的 hash/version 为准，工具快照不能越权充当确认依据。确认对话框展示源/目标当前角色、payload/package/preview hash、request ID、版本与确认幂等键；仅 pending 允许按 request 经 Web Locks 串行完成本地首次分配并迁移 legacy session key；confirming/confirmed 时 full-session owner BFF 的 accepted confirmation_key 覆盖同 request 的旧缓存并固定到当前 tab，另一 tab 改写不得替换，缺失 accepted key 必须 fail-closed。BFF 补键前重查 target 当前角色，仅 editor/admin 返回该键，viewer 的 confirmation_key=null，non-owner 与 scoped target DTO 均不返回该键。Web Locks 或 localStorage getItem/setItem 不可用时新分配 fail-closed、不得发确认；已接受键由 BFF 恢复，不伪造 sessionStorage 跨 tab 能力，cancelled/expired 不直接重复。慢确认禁止 Escape/backdrop 双提交，403/404/409 与撤权清空旧权限结论。Share 回执只有 `ready` 才能恢复为 confirmed；`copying` 保持 confirming 供后续重试，不能在目标材料尚未发布时写入终态。
- `run_create` 回执只表示 planning/既有 run；`run_expansion_resume` 另作第二门。items 预览分页只展示 `source_job_id + params`，每页同时核对 API 实际 `planning_content_hash` 与 `items_total`，并显示实际 preview hash；hash 缺失/不匹配或总数不符时禁确认。UI 不展示 target spec、bundle/storage key、签名 URL 或内部 planning 身份。
- M57 的 `scripts/e2e/run_expansion_environment.py` 同一隔离实例增加 editor/viewer、真实 member session 和 Share target；确定性 ACP 只回放由真实 scoped token 创建的 request 回执。`smoke-studio-agent-workspace.spec.ts` 走真实 API 验证 Share、取消、双门、幂等、撤权和角色矩阵，并向统一 `UI_ACCEPTANCE_DIR/1569-studio-agent-workspace/` 输出桌面/移动截图。

## Quality Impact

- `tests/routes/test_studio_agent_cross_workspace_reads.py` 覆盖批量发现、viewer/editor/admin/non-member、撤权/降级/禁用、bound-home 与 legacy 行为、真实 MCP→API 调用、IDOR、发布 YAML/config/config_schema 的一致脱敏和拒绝零服务调用；`tests/routes/test_studio_agent_cross_workspace_content_reads.py` 以真实 PostgreSQL 持久化 revision 和临时 git 仓库覆盖 loader 前历史 secret 脱敏、stored 内容不变、target-owned/group skill、viewer/editor/admin、display-only、home binding 不变、跨 key 隔离、控制字符前置拒绝、合法分隔符/Unicode tag、non-member/unknown 同形 404、降级/撤权与真实 MCP→API 调用；`tests/routes/test_studio_agent_skill_tools.py` 同时覆盖 legacy、人工 catalog 与 raw-path 同族入口。
- `tests/routes/test_route_assembly.py` 钉住新面不挂通用 home guard；新 API 测试另钉住 16 条 GET 走 target viewer guard、1 条 pending POST 单独走 target editor guard。
- `tests/mcp_server/test_tool_names.py`、`test_router_contract.py`、`test_tools.py` 与 `test_action_tools.py` 钉住注册清单、真实路由模板、工具数量、严格 payload forwarding 和 async loopback 约束。
- `tests/db/studio_agent_action_requests/` 覆盖 immutable intent、TTL、幂等、CAS、租约恢复与 migration rewind；`tests/routes/test_studio_agent_action_requests.py` 覆盖匿名/non-member/viewer/editor/admin、撤权降级、IDOR、hash 篡改、双 confirm、CSRF 与拒绝零副作用。
- `tests/routes/test_studio_agent_cross_workspace_release.py` 用真实 package/Share service 与对象存储仿真覆盖 package 创建、source viewer+target editor、S3/material 零副作用、confused deputy 和回执崩溃恢复；`tests/services/studio_agent_action_requests/test_run_double_gate.py` 真实走 planning → preview → resume → lineage，并验证 planning 不重复。
- `tests/routes/test_studio_chat_workspace_access.py` 与 `tests/auth/test_studio_member_tools.py` 覆盖 full-session discovery、request-owner、session IDOR、member 直接 REST 和降级/撤权；`tests/routes/test_studio_agent_prompt_tools.py` 以真实 API + PostgreSQL 钉住 editor 的 validate/compare/node-prompt 仅限无状态 POST、PUT 403 且草稿原文与代次不变、viewer/non-member/unknown 边界及 admin 保存不回归；`tests/mcp_server/test_http_app.py` 对抗直接 MCP authoring 与本地 staging；`tests/mcp_server/test_member_local_staging.py` 以 viewer/editor、admin→member 遗留 token、stdio/HTTP 双 transport 和爆炸替身钉住 4 个 output_path、2 个 files_path 及 code/html/file path 在任何本地读写前拒绝，并保持 admin 与 non-member/unknown 语义。Vitest 覆盖真实 DTO、重复/慢/错误/焦点/items_total；统一隔离 Playwright 覆盖端到端业务结果和 390px/视觉间距。
- `tests/mcp_server/test_member_access.py` 用 `threading.Event` / `asyncio.Event` 分别阻塞 session 与 workspace role 查询，证明独立异步任务可在查询释放前推进，且下游工具只能在授权通过后执行；同文件以 `run_sync` 爆炸替身钉住 admin/非 tools/call 快路径零线程切换、viewer/editor 权限和 session/workspace 错误映射，不使用 wall-time 阈值作为正确性判据。HTTP MCP 仅将 member `tools/call` 的授权经 `anyio.to_thread.run_sync` 移出 ASGI event loop；admin 继续由 scoped-token wrapper 提前绕过，member 非 `tools/call` 在进入线程前同步早退。
- #1636 的 `tests/routes/test_studio_agent_authoring_actions.py` / `test_studio_agent_authoring_local_actions.py` 覆盖五类真实 action、viewer/nonmember、owner/key/hash、撤权降级、base 竞态、并发/回放、TTL、回执崩溃恢复、无发布/运行/relock/传播副作用；`tests/services/test_node_code_draft_cas.py` 与 Prompt 显式 base 回归钉住真实 CAS 竞态。
- 合并依赖中的 membership revocation 改动后，应重跑同一权限矩阵及 quick gate；独立对抗评审按 IDOR、confused deputy、撤权、payload/hash 篡改、并发双确认、崩溃恢复和敏感元数据攻击面复验。
