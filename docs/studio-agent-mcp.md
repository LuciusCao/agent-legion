# Studio Agent MCP Server

把平台的 studio-agent 工具面（`/api/studio-agent/tools/*`）以 MCP stdio server 的形式暴露给任意外部 agent（Kimi Code、Claude Code 等）。外部（自助）agent 拿到 62 个工具；Studio 对话内绑定会话时是 64 个（多 `get_studio_context` / `get_job_context` 两个会话绑定工具，无会话绑定时它们不注册，#660）。工具名的权威清单是 `server/app/mcp_server/tool_names.py`（与注册结果由测试钉成全等），下面按组说明语义。

workflow、预览面板与节点代码 / prompt 相关工具都是**读取 / 校验 / 草稿或 pending 请求级**：workflow 发布、节点代码发布、回滚、归档与预览面板发布等生效操作永远由人在 Studio 里确认完成（见下方「权限边界」）。**Skill 写工具例外**（`save_skill_version`、`sync_shared_materials`，以及 `create_skill` 的初始 commit）：它们直接提交到 in-place skill 仓库并推进 HEAD，而节点 `skill.ref` 为空或 `latest` 时每次 dispatch 都现读该仓库 HEAD（`server/app/skills/manager.py` 的 `checkout_skill`），所以这些写入不经 Studio 发布、下一次 dispatch 即对引用该 skill 的 `latest` 节点生效；只有 pin 到具体 tag 的节点不受影响（重锁定仍是 `make skills-lock` 人操作）。workflow 没有注册概念，它就是 workspace 内部的一份 DAG（workspace id 即 workflow key）。

**创作指引与会话上下文**

- `get_authoring_guide`：内置创作 playbook（本地静态资源，不发 HTTP）。默认返回全文，可传 `section` 按章取：`tool-map` / `flow` / `yaml` / `capabilities` / `agents` / `skills` / `errors`。
- `get_studio_context`：读会话上下文，含画布当前未发布的 draft YAML（仅 Studio 对话内绑定会话时注册）。先检查 binding + 实时 membership，再要求 admin 或 session owner；non-owner 与 unknown 同形 404。

**Workflow（读取、草稿、发布请求）**

- `get_active_workflow`：读激活 revision；无已发布 revision 时返回结构化空态 `{"state": "empty"}`，不报错。
- `validate_workflow` / `compare_workflow`：校验、对比草稿；无基线时 compare 退化为草稿全貌预览。
- `get_workflow_draft` / `save_workflow_draft`（#633；#1226 五轮收口改代次基线）：读写画布同一份未发布草稿。读取无草稿时返回结构化空态（内容字段 null + 当前 `generation`）；保存以 CAS 语义写回完整 `definition_yaml`——携带上次读取的 `generation` 作 `base_generation`（从未写过/发布清空后为当前空态代次），落后即 409 且 detail 携带当前草稿状态（`current_draft.definition_yaml` / `current_draft.generation`），据此 rebase 重试而非静默覆盖。保存后画布与 YAML 编辑器经 turn-end 查询失效同步显示；编辑只落草稿。
- `request_workflow_publish`（#416）：只是「请求」——校验 workspace 未发布草稿通过后挂一条 pending 记录，由人在 Studio 的发布确认对话框里确认/取消，工具本身永不产生 revision；确认走与手动发布完全一致的门禁。
- `get_publish_request_status`：查询发布请求结果（pending / confirmed / rejected / expired / superseded）。

**节点代码与节点 prompt**

- `get_node_code`：读节点代码现状（builtin 源码、已发布自定义代码与待发布草稿）；当前生效 custom 版本另带 `version/code_hash`，供发布回执核对，builtin/none 的 `code_hash` 为 null。
- `save_node_code_draft`：存节点代码草稿；`expected_capability` 声明支持新节点骨架草稿。capless code 节点显式传 `''` 可做精确匹配并授权骨架草稿；缺省或 `null` 不授权未知节点骨架，旧非空 match/mismatch 语义不变。
- `get_node_prompt`：预览节点运行 prompt（平台信封 + 节点指令段；`execution.prompt` 为空时是自动组装的默认指令，非空则整段替代）。
- `save_node_prompt`：写进未发布 draft YAML 的 `nodes.<key>.execution.prompt`，空串清除回默认。

**Agent 定义**（#633；#935 起 Agent 定义只读，见 [remote-execution-runbook.md §6](remote-execution-runbook.md#6-migrating-an-agent-node-between-runtimes-pi--velites)）

- `get_agent_definitions`（只读）：workspace 的历史 Agent 定义清单，每个 Agent 取最新版本，携带全部字段与版本元数据（version / status / definition_hash / created_by / created_at / published_at）；#440 起 Agent 定义不再充当节点执行档案，只读供追溯。
- `get_runtime_models`（只读）：workspace 在线 Worker 声明聚合出的 `{runtime: {provider: [models]}}` 视图。
- `get_agent_runtimes`（只读）：每个 runtime（pi / velites）的 agent 工具目录——工具名、三档 tier（default 预选 / opt-in 显式开启 / forced 带激活条件）与参数。

Agent 定义在本工具面只有只读历史视图；agent 节点的执行档案（`execution.runtime`、`tools`、`requires_labels`、`config_schema`、`skill`）写在 workflow 草稿的节点上，经 `save_workflow_draft` 保存。

**Skill**

- `get_skill`：读 skill；可选 `ref=<tag>` 预览某个 git tag 的内容而不动 lock，非法 tag 返回 404 结构化错误。
- `validate_skill`：校验 SKILL.md + references/output-contract.md + scripts/validate_output.py 三件套，返回结构化错误清单。
- `save_skill_version`：作用于 skill root 下的 in-place 仓库，先校验路径与三件套再写文件，写完校验失败整体回滚，随后 commit + tag；tag 冲突 409。不动锁——pin 节点的重锁定仍是 operator 人操作（`make skills-lock`）；但这是生效写：`latest`（含空 ref）节点下次 dispatch 即跟随新 HEAD，不经任何发布。保存时会把 `_shared/map.json` 映射到该 skill 的材料以相同相对路径拷进仓库并计入 commit（响应的 `synced_files` 列出）；映射路径由共享副本权威裁决，payload 里手工携带映射路径会被 422 拒绝并列出冲突路径，应剔除后重试。
- `create_skill`（#633，workspace 作用域）：在 `~/.agents/skills/<workspace_id>/` 下新建 `<skill_name>` in-place 仓库。skill_name 必须匹配 `^[a-z0-9][a-z0-9_-]{0,63}$`，files 必须一次带齐三件套，目录已存在 409、未知 workspace 404；先校验后写盘，失败即删除半成品目录，可安全重试。初始 commit 以 agent-legion-studio 身份打 tag，同样不动锁、不发布。

**共享 skill 材料**（#633，workspace 作用域）

- `get_shared_materials`：读 workspace 的 `_shared`（map.json + references/ + scripts/）；无 `_shared` 时返回结构化空态 `{"map": null, "files": []}`。
- `save_shared_materials`：全量写 `_shared`。map.json 只是其中一个文件，由 agent 直接编写 JSON；先整体校验（路径只允许根下 `map.json` 与 `references/` / `scripts/` 下文件、map schema、逐文件上限）再落盘。`_shared` 不是 git 仓库，审计轨迹就是各 skill 仓库里被同步的 commit。
- `sync_shared_materials`（#673）：把映射材料主动传播进各 skill 仓库——拷入共享源、逐 skill commit 并打 +0.0.1 patch 新 tag（sources 省略即全部映射条目）；逐 skill 隔离返回 synced / skipped / failed + 新 tag，单 skill 失败不中断批次；只动本地 skill 仓库，DB skill lock 与节点 pin 不变——同样是生效写：`latest`（含空 ref）节点下次 dispatch 即取新 HEAD。

**预览面板**（#328）

- `get_preview_guide`：预览面板 playbook（本地静态资源，不发 HTTP）。
- `get_preview_context`：workspace 最近 job 的产物清单 + 单 job 的限幅内容采样，用来对齐真实数据形状。
- `get_preview_panel`：已发布 bundle + 待发布草稿，皆空即内置回落。可选 `output_path` 把完整 JSON 导出到 workspace 暂存目录的新文件（不覆盖已有文件），只返回路径/字节数/SHA-256，供本地提取 html 编辑后再用 `html_path` 存回（#1272）。
- `save_preview_panel_draft`：单文件 HTML bundle，校验非空 / 完整文档 / ≤256KiB，覆盖式草稿。`html` 与 `html_path` 二选一：`html_path` 从 workspace 暂存目录读 UTF-8 HTML（相对该目录，或目录内绝对路径），与 inline `html` 同一 256 KiB 上限，带 `html_path` 时响应中的 `html` 折叠为 `html_bytes`/`html_sha256` 回执（#1272）。响应携带刚写入草稿的 `html_hash`。没有发布工具——发布永远是人在 job detail 页「定制预览」对话框里的点击。

**Job 观测**（#329，全部只读）

- `get_job_context`：会话绑定的 job 上下文——job 详情 + 关注节点 + 该节点其它 job 的近期失败 + 建议动作 payload（仅绑定会话时注册）。与 `get_studio_context` 共用 session owner 判定，member 不能读取其他 member/admin 的会话。
- `get_job_detail`：节点状态/错误、run 清单、产物名清单、声明的 inputs/outputs。
- `get_node_logs`：默认取最近失败 run，路径与密钥已消毒，尾截限幅。
- `read_artifact`：读产物内容，头截限幅。
- `list_jobs`：列最近 job（最新在前），状态过滤 + limit ≤100（MCP 侧收紧，REST 列表上限更高）；响应带 `next_cursor`，传回 `cursor` 入参翻页取更早的 job，不传即最新一页（#1261）。
- `compare_jobs`：对比两个 job，per-node 状态/错误并排 + newly_failed / recovered 摘要。

节点执行类型请使用 `execution_type`；旧字段处于弃用窗口，将在下一完整发布周期的 Phase 2 移除：

| 旧字段 | 替换字段 |
| --- | --- |
| `executor_kind`（Studio job detail/context） | `execution_type`：`"code"` / `"agent"` / `null` |
| `executor_id`（裸 `GET /api/jobs/{job_id}`） | `execution_type`；Worker 身份仍读 `worker_id` |

`execution_type` 为 `null` 且 `route_error` 非空表示节点路由配置错误，此时没有可展示的执行类型，`agent_id` 也为 `null`；不要根据旧字段或节点名称反推为 agent。正常 code / agent 节点分别为 `"code"` / `"agent"`，Agent 身份仍独立读 `agent_id`。弃用窗口内旧字段继续返回，新调用方应立即迁移，不再新增依赖。

job 观测组没有任何生效工具：重跑类动作由 agent 引用 `suggested_actions` payload 输出建议，UI 渲染确认卡片，人确认后由宿主会话走常规 job 路由执行（scoped token 直接调动作端点被拒）。

**跨 workspace 显式 target 读取与 pending action request**（#1569）

- `list_accessible_workspaces`：按当前 scoped token 的发起用户列出可见 workspace 的 `id/name/effective_role` 与 `home_workspace_id`；普通 non-member 不出现，全局 admin 沿用全 workspace 可见语义。角色经一次批量 join 查询取得。
- `get_target_active_workflow` / `get_target_node_code`：读取显式 target 的 active workflow 与节点代码（含当前 custom 生效 `version/code_hash`）。active-workflow 返回 `state/revision/workflow/definition_yaml`（不含 `workflow_key`），YAML 与结构化节点均含发布内容中的 `config/config_schema`；普通连接 key 与超时配置保留，schema 标记为 `secret` 或 `secret_ref` 的配置值（包括 `vault:cms-api-key` 这类字符串引用名）及 config 中的 `secret_ref` marker 统一替换为 `{"secret_set": bool}`。schema 的 `secret` / `secret_ref` 布尔声明仍可读取，这两类属性的历史 `default` / `enum` 值会删除；target 专用链在 stored definition 副本进入 loader 前完成这些清理，YAML 与结构化内容同源，且不修改 stored revision 或新发布校验。脱敏 YAML 中的 marker 不是可复制的引用或秘密值。
- `get_target_skill`：读取显式 target 下经 key 所有权检查的 skill 展示内容；无 `ref` 时读 HEAD 工作树，传 tag 时读该不可变版本。workspace-owned key 不能跨 target 借用，group skill 保持共享只读；不提供编辑快照、本地路径导出、validate 或 save-version，legacy home `get_skill` 的绑定 403 不变。target 与 legacy 的 key/ref 控制字符均在 ownership/catalog DB、repo path 或 git 之前返回 404；合法编码分隔符、带 `/` 或 Unicode 的 tag 保持可读。
- `list_target_jobs` / `get_target_job_detail` / `get_target_node_logs` / `read_target_artifact` / `compare_target_jobs`：读取显式 target 的 job 列表、详情、消毒日志、文本产物和同 workspace 对比；target job detail 不含 `suggested_actions`。产物名支持 `reports/final.json` 等合法嵌套相对路径，MCP 的 `%2F` 编码由 `{artifact_name:path}` 路由承接；`..`、绝对路径、反斜杠与编码 traversal 仍由现有白名单拒绝，不存在的合法名称返回 404。
- `get_target_release_manifest` / `list_target_release_manifest_revisions`：读取 release manifest 当前值与不可变历史；`list_target_release_packages` 按 `created_at` 倒序列包（默认 10、limit 1–100），Agent 选择列表中最新 `shareable=true` 的源包；该只读查询不触发 package operation reconcile/清理。`get_target_release_package` / `list_target_release_package_jobs` / `list_target_release_package_items` 读取裁剪后的不可变包与冻结 job/artifact 身份；上述包响应均不含本地 path、storage key、签名/下载 URL 或 token。
- `preview_target_run_expansion` / `get_target_job_input_sources`：读取 planning 完成后的分页 preview 与 target-owned lineage；preview 同 payload 返回 `planning_content_hash` 和 `items_total` 供第二道 request 精确绑定，不返回内部 planning spec；source 标识不构成二跳授权。
- `request_release_manifest_update` / `request_release_package_create` / `request_package_share` / `request_run_create` / `request_run_expansion_resume`：只创建严格 kind + payload/hash + TTL 绑定的 pending request。相同 user/target/kind 下，exact-key 的终态回放与异 payload 409 优先；不同 idempotency key 的同 payload 请求复用仍处 pending/confirming 的活动行并返回原 id/status/version，不清理历史重复，confirming 复用也不接管 lease。schema v120 的 `studio_agent_action_request_keys` 在同一创建事务持久化初始与复用 key 到 canonical request 的映射，因此复用 key 后续异 payload 仍 409，canonical request 进入 cancelled/expired/confirmed 后该 key 仍回放原请求；缺失、冲突或身份不一致的绑定 fail-closed。viewer 不能创建，editor/admin 也没有直接业务副作用；Share 要求 source viewer + target editor。Share 的 ready result 在 confirm、同键 replay 与崩溃恢复后一致携带 `manifest_material_id`，Agent 经 `get_target_action_request` 取得后可作为 `request_run_create` 的 material 输入；其他 action kind 不生成该标识。run expansion 的第一次 full-session confirm 才 planning，第二次 confirm 绑定 planning content hash + items_total 后才 resume。
- `request_node_code_publish(target_workspace_id, node_key, expected_draft_hash, expected_capability, idempotency_key, ttl_seconds=3600)`（#1659）：为显式 target 的当前 code 节点草稿创建 `node_code_publish` pending request。创建与确认都按 active revision 重查节点存在、`type=code`、capability 和 draft hash；未知/start/agent 节点拒绝，草稿替换或 capability/hash 变化返回 409，未确认不发布。只有 request owner 的 full-session confirm 才调用既有 `NodeCodeService.publish` 的事务内 hash CAS；cancel 同样 owner-only，scoped token 与 target viewer 不能写。回执携带 `node_key/node_code_version/node_code_hash`，可用 `get_target_node_code` 的生效 `version/code_hash` 核对。Studio 对话按原消息顺序一行一张渲染发布确认卡，严格识别裸 `request_node_code_publish` 与完整 `mcp__agent-legion-studio__request_node_code_publish` 工具名；「查看变更」复用 full-session target code + active Workflow BFF，只对比当前生效代码与 expected hash 对应的原草稿。草稿替换/缺失、节点改型/删除或 capability 变化均显示 stale 并禁止直接确认，不用另一份当前草稿替代原建议；确认仍走统一 full-session BFF，完成后原位置展示 acceptance 的原 node/version/hash，无法重建发布前代码时不伪造历史 diff。
- `get_target_workflow_draft` / `get_target_shared_materials`（#1636）：读取目标未发布草稿的 generation，或共享材料完整可写快照及其 SHA-256；这些真实 base 供后续 pending intent 冻结，不做写入。
- `request_workflow_draft_save` / `request_node_code_draft_save` / `request_node_prompt_save` / `request_skill_version_save` / `request_shared_materials_save`（#1636）：分别绑定 workflow/prompt 草稿 generation、代码 draft hash（null 表示断言无草稿）、Skill HEAD + 新 tag、共享材料全量快照 generation + hash。scoped 调用只落 pending；owner 的 full-session confirm 实时重查权限与 base 后才写目标草稿/本地仓库。Skill pinned lock 不变，latest 在后续 dispatch 跟随新 HEAD；共享材料不自动传播。
- `get_target_action_request`：读取发起人自己的 request 状态与裁剪后的 result；MCP 不注册 confirm/cancel，二者只能由 request owner 的 full-session human 调独立后端路由并完成 CSRF/实时角色/hash/CAS 复核，non-owner 即使 target editor/admin 也与未知 request 同形 404。
- 每个 target 工具的 `target_workspace_id` 必传且必须是非空白字符串；in-app HTTP MCP 在保留 session owner/binding 与 Home membership 检查后，每次按该 target 的当前 membership/role 选择 read 或 request 权限，Home 角色不代替目标角色。缺失、非字符串、空白 target 在预检 fail-closed；C0/DEL、孤立 surrogate、non-member 与 unknown target 同形 404，且 surrogate 在 membership SQL 与审计前由 MCP 和两个 REST target guard 共用的 UTF-8 校验拒绝，foreign 与 unknown job 同形 404。target viewer/editor/admin 的只读能力相同，target editor/admin 才可创建写意图；未分类的新工具默认拒绝，不会因名称或 Home editor 身份意外获得 target 能力。
- 每次显式 target 调用记录一条 `agent_legion.studio_agent_target_audit` JSON 审计，仅含 initiating user、Home、target、operation、result 与 status。result 区分前置拒绝、target REST 2xx、REST 非 2xx、网络失败与未到达 REST，status 使用真实 REST 状态码或失败类别；MCP transport 200 不代表业务成功，pending request 的接收成功也不代表已确认或已写入。审计 JSON 以 `ensure_ascii=True` 转义，NEL/U+2028/U+2029 不能注入续行，消息始终单行且可按 UTF-8 编码；孤立 surrogate 的原始畸形值不进入 target 字段。审计不记录 Authorization、cookie、raw token、token digest、secret、payload、响应正文或网络异常文本。

**权限边界**：MCP server 只是薄转发，真正的约束在后端——scoped token 只能走工具面（草稿/校验/读取，外加上文 Skill 写工具对本地 skill 仓库的提交——它们对 `latest` 节点立即生效），workflow 发布、回滚、归档与预览面板发布等生效操作永远由人在 Studio 里完成（STUDIO-AGENT-001）。token 只存 sha256 digest，明文只在铸造时返回一次。Studio 对话内铸造的 run token（origin='run'）还绑定会话所在 workspace（schema v45，绑定与 token 行同一条 INSERT 原子写入）：legacy home workspace 路径的工具端点对其它 workspace 一律 403；显式 `target-workspaces` 读取与 pending-request 子面按目标 workspace 的实时 membership 鉴权，non-member/unknown 同形 404；admin 的 home 草稿、Skill 与 local repo 写语义不变，普通 member 仅能读取与对话，相应授权域的 editor 另可创建 pending request（显式 target 由 target editor 判定），legacy home authoring 写路由和 MCP authoring 工具均 fail-closed；release/package/Share/run、五类显式 target 创作写入与节点代码发布的实际副作用只能由 request owner 的 full-session confirm 触发。自助 token（origin='user'，本文档流程铸造的）不带绑定，按 workspace 成员关系校验（成员/admin 放行，非成员 404）。注意铸造端点自 P4 起 admin-only——「自助」仅指 admin 用户自助，member 无法铸造新 token（已铸造未过期的 token 在 TTL 内仍可用）。

## 大文件的字节精确编辑（#767/#768）

`get_node_code`、`get_skill`、`get_shared_materials`、`get_preview_panel` 可以传
`output_path="snapshot.json"`，将完整响应直接导出到 MCP 主机的
`<进程 cwd>/data/studio-mcp-files/<workspace_id>/`，只返回路径、
字节数与 SHA-256。同机 agent 可本地解析、修改，再传 `code_path`
（节点源码）、`files_path`（skill/shared 的 JSON 文件列表，亦接受
完整导出响应）或 `html_path`（预览面板 HTML）提交；单个文件条目也支持
`file_path` 替代 `content`。
原来的 inline 参数保持兼容。不要同时提交路径参数和对应正文参数。

完整 skill 编辑导出仅限当前 workspace 自有的 skill；group skill 只能通过
不带 `output_path` 的 `get_skill` 读取原有公开内容，不能导出完整编辑快照。
`get_target_skill` 只有展示读取参数，不支持 `output_path` / `for_edit`。

skill/shared 的路径导出使用后端 `for_edit=true` 编辑快照，不能用展示
接口的投影代替。共享快照包含 `map.json` 原文及全部可写文件（不按扩展名
筛选）；损坏 UTF-8、超过可写上限或不安全的共享目录会整体拒绝导出，
避免重新保存时静默替换字节或删除遗漏文件。Python 构建残留（`__pycache__/`、
`*.pyc`）例外（#1038）：编辑导出按名跳过，全量保存把磁盘上的残留原样保留
（不视为被省略的文件），payload 携带残留路径返回 422；其余非 UTF-8 文件的
422 会提示删除或转换该二进制文件。`save_skill_version` 检查未提交改动时
忽略未暂存的构建残留，提交只含本次声明的文件。

路径只允许该 workspace 暂存目录内的普通 UTF-8 文件，禁止越界与链接。
导出不会覆盖已有文件，读取后仍走原来的权限和内容校验；不会直接发布。普通 member 的 in-app HTTP 调用层禁止 `output_path` 与 `files_path`；两种 transport 共用的 `local_files` 层还会在任何 `_export`、`_load_files` 或 `read_text` 前通过 `/api/auth/me` 重新解析当前用户，只有当前全局 admin 才能继续。因此 stdio 同样禁止 member 使用 `output_path`、`files_path`、`code_path`、`html_path` 和条目 `file_path`，admin 降级后遗留的未过期 token 也不能触达本地 staging；即使对应读取工具本身允许使用，也不能绕过只读边界。
Skill 是增量更新，导出后只保留要提交的非共享映射文件；映射文件应通过
共享材料工具修改其来源。共享材料仍需提交完整文件集，skill 已存在的 tag 仍返回冲突。远程 agent
若无法访问 MCP 主机文件系统，应继续使用 inline 参数。完整操作顺序见
`get_authoring_guide(section="tool-map")`。

## 1. 铸造 token

token 是 **admin 用户**签发的长效 scoped token（P4 起 `POST /api/studio-agent-tokens` 及 list/DELETE 端点全部 admin-only，非 admin 403；origin='user'，默认 168h，上限 720h）：

> 下文示例 base URL 默认写 `http://127.0.0.1:8000`；若使用 dev 栈，后端默认端口为 `8001`（prod 为 `8000`），请按需替换。

```bash
# 登录拿 session cookie
curl -c /tmp/al-cookies.txt -X POST http://127.0.0.1:8000/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username": "<用户名>", "password": "<密码>"}'

# 铸造（明文 token 只在这一次响应里出现，立即收好）
curl -b /tmp/al-cookies.txt -X POST http://127.0.0.1:8000/api/studio-agent-tokens \
  -H 'Content-Type: application/json' -H 'x-agent-legion-request: 1' \
  -d '{"ttl_hours": 168}'
# -> {"id": "...", "token": "<明文>", "expires_at": "..."}

# 列出自己的 token（只有 id/时间戳，绝无明文或 digest）
curl -b /tmp/al-cookies.txt http://127.0.0.1:8000/api/studio-agent-tokens

# 吊销
curl -b /tmp/al-cookies.txt -X DELETE \
  -H 'x-agent-legion-request: 1' \
  http://127.0.0.1:8000/api/studio-agent-tokens/<id>
```

## 2. 配置 MCP 客户端

> Studio 对话（Workflow Studio 聊天面板）不走这条 stdio 入口：kimi ≥ 0.38 的
> ACP `session/new` 只接受 `type: "http" | "sse"` 的 MCP server，因此对话会话改由
> 后端内嵌的 streamable-HTTP 端点 `/api/studio-agent/mcp` 承载（scoped token 走
> `Authorization: Bearer` header、会话绑定走 `x-agent-legion-mcp-session-id`
> header，随 `session/new` 自动注入，无需任何手工配置）。本节的 stdio 配置只面向
> 自助接入的外部 agent。

服务入口：`uv run python -m server.app.mcp_server`（在仓库根目录下运行）。三个环境变量：

- `AGENT_LEGION_STUDIO_AGENT_TOKEN`（必填，缺失即启动失败）
- `AGENT_LEGION_MCP_API_BASE`（可选，默认 `http://127.0.0.1:8000`）
- `AGENT_LEGION_MCP_SESSION_ID`（可选；自助配置不设置即可——不设置时 `get_studio_context` / `get_job_context` 两个会话绑定工具不注册，工具面为 62 个，#660）

### Kimi Code

写进项目级 `.kimi-code/mcp.json`（或用户级 `~/.kimi-code/mcp.json`），见
[Kimi Code MCP 文档](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/mcp.html)：

```json
{
  "mcpServers": {
    "agent-legion-studio": {
      "command": "uv",
      "args": ["run", "python", "-m", "server.app.mcp_server"],
      "cwd": "/path/to/agent-legion",
      "env": {
        "AGENT_LEGION_MCP_API_BASE": "http://127.0.0.1:8000",
        "AGENT_LEGION_STUDIO_AGENT_TOKEN": "<上一步铸造的明文 token>"
      }
    }
  }
}
```

### Claude Code

项目根 `.mcp.json`（或 `claude mcp add-json`），格式相同：

```json
{
  "mcpServers": {
    "agent-legion-studio": {
      "command": "uv",
      "args": ["run", "python", "-m", "server.app.mcp_server"],
      "cwd": "/path/to/agent-legion",
      "env": {
        "AGENT_LEGION_MCP_API_BASE": "http://127.0.0.1:8000",
        "AGENT_LEGION_STUDIO_AGENT_TOKEN": "<上一步铸造的明文 token>"
      }
    }
  }
}
```

配置后新 session 里会出现 62 个 `mcp__agent-legion-studio__*` 工具（无会话绑定的外部接入；Studio 对话内为 64 个）。
- token 泄露处置：`DELETE /api/studio-agent-tokens/<id>` 吊销即可，即刻生效。
- token 到期或吊销后 MCP 调用返回 `HTTP 401: ...` 文本，按第 1 节重新铸造并更新配置。
- 依赖钉在 `mcp>=1.12,<2`：mcp 2.0 移除了 `mcp.server.fastmcp`，独立 fastmcp 3.x 与之不兼容（见 pyproject.toml 注释）。
