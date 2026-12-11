# Studio Agent 跨 Workspace 创作 HTML 原型（#1636）

状态：**已处理原 reviewer 两轮提出的全部 P1/P2/P3，等待 `agent-382` 对最新 moved tip 复验，之后再交维护者验收**。本目录只有离线交互原型、现状核查与验证截图；不包含生产 UI、API、MCP、数据库 schema 或迁移修改，不开 PR。维护者明确确认前不得进入生产实现。

核查基点：`46d988f38f3b81ed0d06616a83fd6c7f449b7728`（2026-12-11）。Issue 全文：[LuciusCao/agent-legion#1636](https://github.com/LuciusCao/agent-legion/issues/1636)。现行协议权威说明：[studio-agent-cross-workspace-access.md](../../architecture/studio-agent-cross-workspace-access.md)。

## 打开方式

直接用 Chromium 打开 [`index.html`](index.html)，或在仓库根目录运行：

```bash
open docs/prototypes/studio-cross-workspace-authoring/index.html
```

HTML 内联全部样式、Material 风格 SVG 图标和脚本，无构建步骤、无外部字体、无网络请求。所有 Workspace、用户、request、hash、commit 与时间都是通用虚构数据；“模拟业务效果次数”只是验证状态机的页面计数，不对应真实写入。

顶部「当前用户全局角色 / 创作请求类型 / Request 状态 / 服务端竞态 / Workspace 权限读取」是**原型演练工具，不是拟上线 UI**。下方才是建议验收的 Studio Agent 界面。

## 建议先确认的产品决策

1. **A → B 的主路径是显式 target pending action，不要求先切换 Home。** 在同一 session 读取 A 的 workflow、节点代码、脱敏 `config/config_schema` 和经授权 skill，再对 B 创建创作请求；只有 full-session 人工确认后才执行。
2. **Home 切换是独立的会话范围变更，不是第二条创作写通道。** 它只改变后续对话的默认 Home，展示目标与当前角色并另行确认；切换本身不保存草稿、不创建 commit、不发布、不运行。
3. 已有 pending intent 的 `target_workspace_id` 永不随 Home 切换重写。显式 target 请求不从 target 回退到 Home，也不因 Home 变化自动重定向。
4. Admin 既有 Home 工具与 Studio 发布入口保持原行为；member 的 legacy Home authoring 继续关闭。本原型新加的「创作请求」入口始终走显式 target pending action，包括之后 target 恰好等于当前 Home 的演示卡，避免悄悄切换写语义。
5. 首版建议只允许 target `editor/admin` 请求并确认 Home 切换；`viewer` 保持会话与业务只读。若维护者希望 viewer 也能切换只读 Home，应作为单独权限决策，不与创作写权限混合。
6. 现有 `release_manifest_update`、`release_package_create`、`package_share_create`、`run_create`、`run_expansion_resume` 的 kind、确认门、Share source/target 角色和 Run 双门均保留。本原型中的 Share/Run 按钮仍只填入给 Agent 的请求指令，不直接执行。

## 现状代码证据

### 现行 UI 与视觉

| 已核实行为 | 代码证据 |
| --- | --- |
| 全局 admin 进入完整 Workflow Studio；member 进入独立 Studio Agent 对话页 | [WorkflowStudioPage.tsx](../../../frontend/src/pages/WorkflowStudioPage.tsx#L6-L10) |
| Admin 的 Agent 是 Studio 画布上的非模态 Dock，默认 572×704；隐藏不卸载对话子树 | [StudioChatDock.tsx](../../../frontend/src/features/workflowStudio/chat/StudioChatDock.tsx#L40-L95)、[AgentPanelDock.tsx](../../../frontend/src/features/agentPanelDock/AgentPanelDock.tsx#L194-L236) |
| Agent 选择、会话菜单和新对话位于顶部；Dock 形态通过 title portal 注入 | [StudioChatSessionBar.tsx](../../../frontend/src/features/workflowStudio/chat/StudioChatSessionBar.tsx#L31-L74) |
| 「对话 / 后台任务 / Workspace 权限」已经是三个同级 tab；支持 Arrow/Home/End | [StudioChatViewTabs.tsx](../../../frontend/src/features/workflowStudio/chat/StudioChatViewTabs.tsx#L5-L11)、[同文件键盘处理](../../../frontend/src/features/workflowStudio/chat/StudioChatViewTabs.tsx#L35-L47) |
| Workspace 权限直接在 Dock 内容区展示 Home/Target 与 `effective_role`，没有独立 Workspace drawer | [StudioWorkspaceDiscovery.tsx](../../../frontend/src/features/workflowStudio/chat/StudioWorkspaceDiscovery.tsx#L43-L185) |
| 权限读取在途/失败会锁定输入；只有 target editor/admin 可创建 request | [studioWorkspaceAccess.tsx](../../../frontend/src/features/workflowStudio/chat/studioWorkspaceAccess.tsx#L62-L99) |
| 现有确认卡先读 full-session BFF 权威快照，再启用确认；取消仅 pending；重复确认展示幂等回执 | [StudioAgentActionRequestCard.tsx](../../../frontend/src/features/workflowStudio/chat/StudioAgentActionRequestCard.tsx#L39-L113)、[状态与按钮](../../../frontend/src/features/workflowStudio/chat/StudioAgentActionRequestCard.tsx#L115-L268) |
| 确认框复用 MUI Dialog，busy 时禁 Escape/关闭，退出后恢复触发点焦点 | [StudioAgentConfirmationDialog.tsx](../../../frontend/src/features/workflowStudio/chat/StudioAgentConfirmationDialog.tsx#L38-L95) |
| 403/404/409 分别映射撤权、不可访问与 hash/version/业务状态变化 | [useStudioActionConfirmation.ts](../../../frontend/src/features/workflowStudio/chat/useStudioActionConfirmation.ts#L19-L29) |
| 实际验收已钉住顶部控件、三 tab、无 Drawer/backdrop、390px 与短视口内部滚动 | [studioAgentLayout.ts](../../../frontend/e2e/studioAgentLayout.ts#L18-L94)、[Workspace panel 几何](../../../frontend/e2e/studioAgentLayout.ts#L96-L169) |

视觉直接对照 `frontend/src/theme.ts`、`themeComponents.ts`、`StudioMemberChatPage.module.css`、`StudioChatPanel.module.css`、`StudioChatView.module.css`、`StudioWorkspaceDiscovery.module.css`、`StudioAgentActionRequest.module.css`：Roboto/系统中文字体，`#1a1c1e` 正文、灰色分隔线、蓝色对话/选中态、橙色 pending、绿色 confirmed，MUI Dialog 使用黑色 contained 主按钮与胶囊操作按钮。Admin 画布背景、浮岛、Dock 阴影与 8px 圆角也取自上述现行实现。

本 worktree 未包含 #1569 runner 输出到外部 `UI_ACCEPTANCE_DIR` 的生产验收 PNG；因此现状视觉证据是上述真实组件、CSS 和 Playwright 几何/截图场景，而非把本原型截图冒充生产截图。本目录所有 PNG 均由本原型在真实 Chromium 中生成并逐张查看。

### 角色、读取与 Home 边界

| 已核实行为 | 代码证据 |
| --- | --- |
| `admin` 来自全局 `users.role=admin`；普通 workspace member 只有 `viewer/editor`，角色每次实时查询且不缓存进 token | [studio_agent_workspace_access.py](../../../server/app/auth/studio_agent_workspace_access.py#L13-L19)、[workspace_roles 查询](../../../server/app/jobs/queries/workspace_roles.py) |
| target 读面要求当前用户至少有 target viewer；non-member/unknown 同形 404，不套用 legacy home binding | [studio_agent_cross_workspace_tools.py](../../../server/app/routes/studio_agent_cross_workspace_tools.py#L40-L54) |
| target active workflow 当前只允许 `state/revision/workflow`，不含 `definition_yaml`；节点公开 DTO 也没有 `config/config_schema` | [studio_agent_cross_workspace_contracts.py](../../../server/app/routes/studio_agent_cross_workspace_contracts.py#L34-L45)、[workflow_node_contracts.py](../../../server/app/routes/workflow_node_contracts.py#L36-L64) |
| `get_skill` 仍挂在 legacy home workspace guard；skill key 与 workspace owner 另行精确校验 | [studio_agent_skill_tools.py](../../../server/app/routes/studio_agent_skill_tools.py#L35-L58)、[skill_access.py](../../../server/app/auth/skill_access.py#L32-L72) |
| member 的 MCP authoring 工具目前整体拦截；viewer 只有读，editor 另加现有 request 工具；本地 staging 仍仅全局 admin | [member_access.py](../../../server/app/mcp_server/member_access.py#L13-L39)、[调用前鉴权](../../../server/app/mcp_server/member_access.py#L54-L88) |
| 非 Studio chat 的 member legacy Home Studio authoring 由 `require_studio_authoring` 保持 admin-only | [studio_authoring.py](../../../server/app/auth/studio_authoring.py#L14-L24) |
| 会话创建时把 workspace 固定到 session 与 runtime；现有读取继续校验 session workspace | [service.py](../../../server/app/studio_chat/service.py#L135-L170)、[会话读取](../../../server/app/studio_chat/service.py#L176-L188) |

### 现有 pending → full-session 协议

- 当前严格 union 只有 release manifest/package、Share、Run 五类；`extra=forbid`，默认 TTL 3600 秒、允许 60–86400 秒，confirm 携带 `expected_payload_hash + expected_version + confirmation_key`：[studio_agent_action_request_contracts.py](../../../server/app/routes/studio_agent_action_request_contracts.py#L85-L104)。
- 创建按当前用户/target/kind/idempotency key 幂等，同 key 不同 canonical payload/hash 返回 409；request 阶段只落 pending：[studio_agent_action_requests.py](../../../server/app/services/studio_agent_action_requests.py#L160-L191)。
- confirm 先按当前 human 重新授权，再执行原子 `pending → confirming → confirmed` CAS；同 confirmation key 可 replay，300 秒租约与 heartbeat 支持恢复：[服务入口](../../../server/app/services/studio_agent_action_requests.py#L399-L460)、[JobQueries CAS](../../../server/app/jobs/queries/studio_agent_action_requests.py#L115-L211)。
- 对现有 kind 的 `confirmed` 同 key 重放，持久化查询先比较 payload hash，再检查 confirmed status 与 confirmation key 并恢复原回执；当前身份/target 权限仍重查，首次保存推进 generation 不会触发 pending target-base preflight。[hash 先于 replay](../../../server/app/jobs/queries/studio_agent_action_requests.py#L136-L141)。
- **现行 confirm 没有 request-owner==当前用户校验。** `confirm()` 当前是 authorize + key/CAS；owner 检查存在于 request `get()`。[confirm](../../../server/app/services/studio_agent_action_requests.py#L399-L416)、[get](../../../server/app/services/studio_agent_action_requests.py#L193-L201)。#1636 新创作 kind 必须另加 confirm/replay owner 校验，这是新增收紧而非既有能力；现有 release/Share/Run kind 不暗中改变。
- cancel 只接受 pending，并绑定 payload hash/version；已取消的同 hash 读取可幂等返回：[studio_agent_action_requests.py](../../../server/app/services/studio_agent_action_requests.py#L462-L475)、[cancel CAS](../../../server/app/jobs/queries/studio_agent_action_requests.py#L227-L239)。
- full-session confirm/cancel 路由拒绝 scoped identity；target 创建面要求 editor/admin：[studio_agent_action_requests.py 路由](../../../server/app/routes/studio_agent_action_requests.py#L53-L66)、[confirm/cancel 挂载](../../../server/app/routes/studio_agent_action_requests.py#L252-L280)。
- 治理约束见 `STUDIO-AGENT-003/004`、`STUDIO-AGENT-001`、`VAULT-SECRET-001`、`CONFIG-MANIFEST-001`、`EXEC-SKILL-NODE-001`：[architecture-invariants.yaml](../../../config/architecture/architecture-invariants.yaml)。

## 五类定向创作请求（建议契约，尚不存在）

以下 kind 名称是原型建议，不应误读为已注册 API/MCP 工具。统一复用现有 request envelope、不可变 payload、SHA-256、TTL、request version CAS 与 full-session confirm/cancel；每种业务服务还需自己的目标 base CAS 和请求级稳定幂等身份。

| 建议 kind | 确认后的唯一效果 | 复用的现行语义与必须补齐的并发基线 |
| --- | --- | --- |
| `workflow_draft_save` | 保存 target 的完整未发布 Workflow 草稿 | 复用 `save_workflow_draft_if_unchanged` 的 `base_generation` CAS；空草稿拒绝；stale generation 返回 409 并携带当前状态。[现行工具](../../../server/app/routes/studio_agent_draft_tools.py#L40-L67) |
| `node_code_draft_save` | 保存指定 target/node 的代码草稿并返回新 `code_hash` | 复用 draft-only save 与 capability 校验；当前保存工具没有调用方 base hash，因此新增 target action 时必须补 expected draft identity/CAS，不能只靠 request row version。[现行工具](../../../server/app/mcp_server/node_code_tools.py#L25-L56) |
| `node_prompt_save` | 把 `execution.prompt/prompt_mode` 写入 target 的未发布 Workflow 草稿 | **不可直接复用现成签名。** immutable action 必须冻结 `expected_base_generation`；请求时快照、preflight 和实际 execute 共用该值。生产服务必须新增调用方 base 参数并把该值传给最终 CAS，禁止在执行时重读 generation 后顺带接受新 base；不改 active revision。[现行服务](../../../server/app/services/node_prompt_preview.py#L148-L215) |
| `skill_version_save` | 在 target-owned local in-place repo 创建 commit + 新 tag | 保留文件边界、contract 校验、tag 冲突与 shared sync 语义；新增 expected HEAD/base identity，且绝不改 DB skill lock、不 re-pin/relock。[现行工具](../../../server/app/mcp_server/skill_tools.py#L64-L88) |
| `shared_materials_save` | 原子替换 target `_shared` 的完整草稿快照 | 保留 full-state PUT 的全量预检与 staged swap；新增 expected snapshot content hash/generation，防止覆盖确认前的新材料。不自动传播、不创建 skill 提交。[现行服务](../../../server/app/routes/studio_agent_shared_tools.py#L120-L138) |

这些 action 都不新增 target 发布按钮。已保存草稿/本地版本由人沿用现有 Studio 审查和发布路径；代码实体发布仍使用已有 `expected_hash` 保护，Workflow 发布仍产生正式 revision。

### Review 后收紧的协议不变量

- **Prompt 冻结 base 是生产必改任务。** 现行 `save_node_prompt` 在 [:168-174](../../../server/app/services/node_prompt_preview.py#L168-L174) 执行时读取当前 draft generation，并在 [:207-208](../../../server/app/services/node_prompt_preview.py#L207-L208) 使用刚读到的值 CAS；现有请求契约 [:41-49](../../../server/app/routes/workflow_node_prompt_contracts.py#L41-L49) 也没有 expected base。因此 `node_prompt_save` 不能仅复用该签名。新 immutable action 在创建时保存 `expected_base_generation`；preflight 和 execute 均向下游传这个冻结值。下游可以读取内容用于构建，但不得把重读到的更新 generation 当成调用方许可。生产回归必须实际覆盖创建时 7 → 确认前他人推进 8 → preflight/execute 均 409 且草稿不变。
- **Confirmed 回放有明确短路顺序。** 当前用户身份/权限先通过；新创作 kind 再执行新增的 request-owner==当前用户校验；immutable payload hash、request status 与相同 confirmation key 也必须通过。只有这些校验全部成功才恢复原 result。Hash mismatch、wrong owner、wrong key 均拒绝且不恢复原回执。`target base` 只用于尚未接受的 pending 首次执行，不在合法 confirmed replay 中重跑。若撤权/降级，返回 403/404 且新增效果为 0，原 result 和原效果计数保持可审计。
- **Version 409 与内容 hash 409 不混为一谈。** 仅 row version 漂移时，权威 BFF 重读返回同一 request ID、同一 immutable payload hash，但展示实际新版本（原型 1→2）并使用新的 expected_version/confirmation key；这是一次新的明确 CAS 确认。若规范化内容/hash 真变化，旧 intent 绝不被原地改写：权威读取后由 Agent 创建替代 pending request，原型从 `req_workflow_01` / H1 变为 `req_workflow_02` / H2，替代行从 version=1 开始并使用新 key。按钮明确标为「读取并生成替代请求」；创建 pending 仍无业务写，替代请求还需人工确认。
- **Prepare 也有双层权限门。** 按钮和事件 handler 共同要求当前 Home 可对话、目标实时为 editor/admin、权限读取成功且非 busy/dialog。Viewer、non-member、权限 loading/error/empty 时，即使直接派发 `click` 事件也不能改 composer；发送禁用不是权限边界。
- **Switch intent 是通用 target 模型。** 每次点击把实际 `target_workspace_id` 固定进 pending switch；request identity 与 payload hash 使用同一份 `session + 当前 Home + target` 身份材料，key 又绑定派生 request ID。不同 Home 指向同一 target 也得到不同 identity/hash/key。切到 B 后还能合法切回原 Home，不能出现其他卡片上 enabled 但固定写 B 的无效入口。
- **不伪装第二会话已建模。** 本原型只有 migration 会话可选；「上游配置只读审查」显示“原型未建模 / 不可选”，按钮原生 disabled，handler 也拒绝。因此不能把 migration 的消息、composer、Home 或 request 标签贴到另一 session。生产实现必须按 session 分别加载/保存这些状态。

### Secret 与 skill 读取建议

- target active workflow 增加**结构化 allowlist** 的节点 `config/config_schema` 投影，不把不透明 `definition_yaml` 重新引入 target 读面。
- 非敏感配置（例如 connection key、超时、普通业务参数）可读；`secret: true` 字段只呈现 `secret_set` 等脱敏状态。返回值不含 vault 明文/密文、本地 path、storage key 或 signed URL。
- A 的 secret 值与 A 私有 `secret_ref` 都不能复制到 B。B 只能使用 B 已有的目标引用或在草稿中保持待配置；`secret_set` 只是展示标记，不能被当作配置值写回。发布前仍由 B 的现有校验和人补齐。
- 新 target skill 读只接受精确 owner 等于显式 target 的两段 key，并要求当前用户至少 target viewer。Group skill 的现有共享读边界不扩大；member 不因此获得 `for_edit`、`output_path/files_path` 或本地 repo staging。
- 读取 A 不授予 B 的任何权限，读取 B 也不授予 A；每个 target 调用分别实时鉴权。

## 权限矩阵

「现行」列描述核查基点；「原型建议」只涉及 #1636 新面。`admin` 均指全局 admin，不是新增 workspace admin 成员角色。

| 操作 | viewer | editor | 全局 admin |
| --- | --- | --- | --- |
| 发现自己的 Home/Target、读取当前角色 | 可以（现行） | 可以（现行） | 可以，所有可见 workspace 的 `effective_role=admin`（现行） |
| target workflow、节点代码、job/日志/产物等只读面 | 可以（现行） | 可以（现行） | 可以（现行） |
| target 脱敏 `config/config_schema`、target-owned skill | 可以（原型建议） | 可以（原型建议） | 可以（原型建议） |
| 创建五类创作 pending request | 不可以，403 | 可以，仅 pending（原型建议） | 可以，仅 pending（原型建议） |
| 读取自己创建的 request | 可以（现行语义保留） | 可以 | 可以 |
| full-session confirm/cancel 五类创作 request | 不可以；确认键不下发 | 可以，确认时重查 target editor（原型建议） | 可以，确认时重查全局角色（原型建议） |
| 新 target 面 scoped token 直接保存/发布/运行 | 不可以 | 不可以 | 不可以；admin 身份也不能让 scoped token 在新 target 面越权，legacy Home 草稿语义另按现状保留 |
| 请求并确认 Home 切换 | 不可以（首版建议） | 可以，目标须 editor（原型建议） | 可以（原型建议） |
| member legacy Home authoring | 不可以（现行保留） | 不可以（现行保留） | 不适用；admin 继续现有完整 Studio |
| Share / Run / 现有 release action | 保持现行 viewer 限制 | 保持现行 pending + full-session 确认 | 保持现行行为 |

撤权或降级不能仅靠按钮禁用：服务端必须在 confirm 时重新检查。Viewer 可以看到自己已有的 request 只读回执，但不能确认、取消、准备创作或修改 Home。

## 操作路径

### 1. 同一会话读取 A、在 B 保存草稿

1. 默认是 Home=`内容移植协调` 的 member editor；顶部选择 Agent 和会话的位置不动。
2. 打开「Workspace 权限」→ Workspace A「读取」。在同一 tab 内展开 Workflow、节点 config/config_schema、节点代码与经授权 Skill；secret 只显示 `secret_set`。
3. Workspace B「创作请求」只会把显式 target 指令放入 composer 并返回「对话」，不会直接创建业务效果。
4. 对话中的 `workflow_draft_save` 卡保持 pending，模拟效果为 0。点「完整会话确认」，核对目标 B、当前角色、Action kind、内容 hash、base generation、request version、TTL 与确认幂等键。
5. 首次确认后才显示草稿回执，效果计数为 1；卡片明确「未发布」。把服务端竞态设为“目标 base identity 已变化”模拟首次保存推进 generation，再次点「重复确认（幂等）」仍使用同一 key、恢复 generation=8 的原回执且计数为 1，不重新做 pending base preflight。另选“确认前撤权”会 404，原回执仍保留且没有新增效果。
6. 顶部的请求类型选择器可依次演练其余四类；它们各自只生成草稿、本地 skill commit+tag 或 `_shared` 快照回执。

### 2. 可选：确认后切换 Home 到 B

1. 先在 composer 输入未发送文本，顶部 Agent 切为 Velites，用于验证上下文保留。
2. 「Workspace 权限」→ B「切换 Home 请求」，查看独立 `session_home_switch` 确认框；它展示原 Home、实际点击的 target、目标当前角色、由 session/Home/target 派生的 request identity 与 switch payload hash，以及 CAS、TTL 和确认幂等键。
3. Escape/返回只关闭对话框，Home 不变。点「确认切换 Home」后，Home 与授权范围立即可见，42 条对话上下文、session ID、Agent 与未发送文本保留。
4. 原 `req_workflow_01` 仍指向 B，模拟业务效果仍为 0；切换没有替代创作确认。若确认前角色变化，必须基于新角色重新确认。
5. 再进入「Workspace 权限」，原 Home「内容移植协调」的切换入口仍有效；点击后 dialog 的 target、request ID/hash 都不同于 B 的 switch，确认后切回原 Home，原创作 request 仍属于 B。
6. 顶部第二会话标为“原型未建模 / 不可选”；即使直接派发点击事件，migration 的消息、composer、Home 和 request 也不会挂到该标签下。

**生产实现约束：**现有 run token 的 `scoped_workspace_id` 与 live runtime 绑定，不能只改 DB `workspace_id` 或前端标签。Home switch 分片必须设计旧 token 撤销、新 token/运行时绑定及 ACP 会话恢复，保证历史不重复注入、旧 generation 不能再写；该时序不属于本 HTML 的真实能力。

### 3. 角色、异常和键盘

- 「当前用户全局角色」切换 admin/editor/viewer：admin 显示 Studio 画布 + 非模态 Agent Dock；member 显示独立对话页。Viewer 的新对话、composer、创作、Share/Run、Home 切换与 confirm/cancel 均不可用。
- 「Request / 读取状态」演练快照加载、读取失败、confirmed、cancelled、expired。首次 full-session 读取成功前按钮保持禁用；终态只能由有当前写权限且权限刷新成功的用户准备重新发起指令，viewer 或权限 loading/error 时按钮和 handler 均拒绝。
- 「Workspace 权限读取」演练 loading、错误重试、空 target 和长名称。错误时旧角色结论失效；空 target 不显示可写入口。
- Tab 上使用 ArrowLeft/ArrowRight/Home/End；对话框支持双向 Tab 圈定、Escape/返回与焦点恢复，busy 时禁止重复提交和关闭。
- 390px admin 的 Dock 标题/关闭按钮占第一行，Agent/会话控件占第二行，tabs 顺序跟在标题栏后。除页面宽度外，还必须用 `elementFromPoint` 和真实 Playwright 点击验证关闭按钮不被 tab 覆盖，关闭后焦点到重开按钮，重开后回到 Agent 选择器。
- 直接把浏览器视口设为 390×844，可检查内部滚动、长名称、长 hash 换行和完整操作按钮。

## 竞态与副作用矩阵

| 场景 | 原型结果 | 生产语义要求 |
| --- | --- | --- |
| pending 未确认、Escape、返回 | 状态仍 pending，效果 0 | 不写 draft、local repo、DB 业务实体、S3，不发布/运行 |
| 取消 pending | cancelled，效果 0 | full-session + CSRF + hash/version + 当前角色；不取消 confirming 的未知结果 |
| 首次 confirmed 后目标 generation 已推进，再同 key 重放 | 恢复 generation=8 原回执，效果仍 1 | 先重查身份/权限、新创作 owner、integrity 和同 key，再直接恢复原 result；不重跑 pending target-base preflight |
| Confirmed + payload hash mismatch | 409；不恢复原回执，原效果仍 1 | hash 校验先于 confirmed/key 回放；不得因已 confirmed 而跳过 immutable integrity |
| Confirmed + wrong confirmation key | 409；不恢复原回执，无新增效果 | persisted key 与提交 key 必须相同；不得绕过 key/CAS |
| Confirmed + wrong request owner | 404；不恢复原回执，无新增效果 | 仅 #1636 新创作 kind 新增 owner==当前用户；现有 kind 不在此暗改 |
| Request version CAS 失效 | 409，效果 0；权威重读后 version 1→2、确认 key 改变，payload hash 不变 | immutable 内容无需伪造新 hash；使用新 expected_version/key 做下一次明确确认 |
| 实际 payload/content hash 不一致 | 409，效果 0；权威重读后显示新 request ID/hash（R1→R2、H1→H2） | 旧 intent 不可改；生成替代 pending（version=1、新 key），再经人工确认，不能用相同旧值直接成功 |
| 目标 draft generation/content 已变化 | 409，效果 0；旧请求禁止盲重试 | 不覆盖新内容；原 intent 不可变，由 Agent 基于新 base 创建新 request，再走一次人工确认 |
| TTL 到期 | expired，确认入口消失，效果 0 | 到期不执行；只能重新发起，不能复活旧 intent |
| 确认前 target 撤权（含 confirmed 回放） | 404，新增效果 0；已 confirmed 的原回执保留，pending target 从可见列表移除 | non-member/unknown 同形 404；身份/权限校验先于 replay recovery 或业务 service |
| 确认前 editor→viewer | 403，效果 0；刷新后只读 | 不沿用请求时角色；Home switch 若角色展示变化也要求重新确认 |
| Home switch 成功 | 上下文保留，业务效果 0 | 只改变后续默认 Home；已有 request target 不变；处理 token/runtime generation |

对于 local git 或文件系统的执行后回执失败，生产实现必须像现有 action 一样保留 confirming/可恢复未知结果，不得把“可能已经 commit/替换”的操作当纯 preflight 直接重来。新五类的故障注入必须证明恢复不会双写。

## 最小分片建议

1. **只读补齐（独立 PR）**：target 节点 `config/config_schema` 的结构化脱敏 DTO + target-owned skill GET + full-session BFF + 同 tab 展示。覆盖 viewer/editor/admin、non-member、撤权、skill owner、secret/path/URL 裁剪；不含任何写操作。
2. **首个创作垂直切片（独立 PR）**：只做 `workflow_draft_save`，按 contract → service → focused route/MCP → full-session BFF → 复用现有确认卡；落实 target generation CAS、业务幂等与真实 A 读/B 草稿 E2E。不要同时改 Home 绑定。
3. **其余创作 kind 分片**：`node_prompt_save` 必须先改下游服务契约，接收 immutable action 的 `expected_base_generation` 并在 preflight/execute 共用，不能沿用执行时重读并接受新 base 的现签名；`node_code_draft_save` 先补实体 base CAS；`skill_version_save` 与 `shared_materials_save` 分别处理 local git HEAD/tag、全量快照 CAS、崩溃恢复和故障注入。每片保留相同角色矩阵与零副作用拒绝测试。
4. **可选 Home switch（最后独立分片）**：session ownership、session/workspace version CAS、旧 token 撤销、新 runtime/token 绑定、ACP 恢复与上下文不重复；明确 viewer 规则、在途 turn/confirmation/pending request 的处理。它不得成为首个创作写 PR 的隐式依赖。
5. **UI 复用而非新通道**：保留顶部 Agent/会话管理和三个 tab，扩展现有 `StudioAgentActionRequestCard/Details/ConfirmationDialog` 的 kind-specific 摘要；不新增 Workspace drawer，不让 scoped 浏览器持有 Agent token。

## 非目标

- 不在本阶段修改生产代码、OpenAPI/generated types、MCP 注册、数据库 schema/migration 或架构 registry，不创建 PR。
- 不让 scoped token 经新 target 面直接业务写，不自动批准，不把「本次对话全部允许」扩展为跨 Workspace 业务授权；legacy Home 草稿工具语义不因本提案暗改。
- 不直接发布 Workflow/节点代码，不自动运行，不自动 re-pin/relock skill，不把共享材料保存扩展成自动传播。
- 不改变 group skill 共享读模型，不开放 member 本地 staging，不返回 secret、私有 source ref、本地路径或下载凭据。
- 不新增 preview panel 写操作、不创建全局 workflow catalog、不增加 capability/global/active revision fallback。
- 不引入另一套 Workspace drawer 或 member Home 写通道；现有运行、Share、release 和人工发布行为不因本原型改变。
- 不对现有 release/Share/Run kind 暗中追加 owner-only confirm/replay；若要对全部既有 kind 收紧，另立独立安全变更与兼容评审。

## 浏览器证据

使用项目现有 **Playwright 1.61.1** 驱动真实 **Chromium 149.0.7827.55**，`file://` + `offline=true`。本轮修复后的完整矩阵 **30/30 通过**，`pageerror=0`、console error=0、无 file 之外请求。检查覆盖：

- 未确认、Escape/返回、首次确认、重复确认同 key、五类 kind 的 draft/local-only 回执；
- 取消、TTL、version 409 后 version/key 实际更新、hash 409 后替代 request ID/hash/key、目标 generation CAS、确认前撤权/降级；
- A 的 workflow/config/config_schema/skill 读取、B 的创作指令、现有 Run 请求语义；
- Home 切换目标/角色确认、42 条上下文、Agent、session 与未发送输入保留、业务效果为 0；B→原 Home 的独立 intent 派生与第二 session 不可混用；
- viewer/editor/global admin、加载/错误/空权限/重试、tab 键盘、modal 双向焦点圈定与恢复、busy 防重复；
- admin 非模态 Dock 关闭/重开焦点；真实 390×844 的 Workspace、确认框、长名称、viewer/admin 均无页面横向溢出。

另有五类 request 的 64 位 hex SHA-256 与各自 target-base 409 零效果组合检查，以及 Home switch 确认前撤权/降级、错误焦点、上下文不变和 backdrop 关闭零效果专项通过。

截图均已逐张查看：

| 文件 | 内容 |
| --- | --- |
| [`01-desktop-workflow-confirm.png`](screenshots/01-desktop-workflow-confirm.png) | Workflow 草稿 full-session 确认，目标/角色/kind/hash/CAS/TTL/key |
| [`02-desktop-target-read.png`](screenshots/02-desktop-target-read.png) | A 的 Workflow、脱敏 config/config_schema、代码状态与 target-owned skill |
| [`02b-desktop-workspace-cards.png`](screenshots/02b-desktop-workspace-cards.png) | 三个同级 tab、Home/Target、现行 Share/Run 与新创作/Home 请求入口 |
| [`03-desktop-home-switch.png`](screenshots/03-desktop-home-switch.png) | Home 切换独立确认、目标角色、hash 与零业务写说明 |
| [`04-desktop-home-switched.png`](screenshots/04-desktop-home-switched.png) | Home=B、当前授权范围、42 条上下文、Velites 与未发送输入保留 |
| [`05-desktop-confirmed.png`](screenshots/05-desktop-confirmed.png) | 绿色草稿回执、generation=8、未发布、单次效果 |
| [`05b-desktop-idempotent-replay.png`](screenshots/05b-desktop-idempotent-replay.png) | 首次确认后目标 generation 已推进，同 key 回放仍恢复原回执且不跑 base preflight |
| [`06-desktop-viewer.png`](screenshots/06-desktop-viewer.png) | viewer 的 Home/Target 只读与禁用写操作 |
| [`07-mobile-workspace-390.png`](screenshots/07-mobile-workspace-390.png) | 390px 顶部控件、三 tab、脱敏读取与内部滚动 |
| [`08-mobile-confirm-390.png`](screenshots/08-mobile-confirm-390.png) | 390px 确认框、长 hash 换行、焦点圈与固定可见操作区 |
| [`09-mobile-long-names-390.png`](screenshots/09-mobile-long-names-390.png) | 390px 长 Workspace 名称与全宽操作按钮 |
| [`10-desktop-admin-dock.png`](screenshots/10-desktop-admin-dock.png) | 全局 admin 的现有 Studio 画布 + 572px 非模态 Agent Dock |
| [`11-desktop-access-error.png`](screenshots/11-desktop-access-error.png) | 权限读取失败、旧角色失效与安全重试 |
| [`12-desktop-hash-replacement.png`](screenshots/12-desktop-hash-replacement.png) | hash 409 后权威重读生成新 request ID/hash 的替代 pending，旧请求未执行 |
| [`13-mobile-admin-dock-390.png`](screenshots/13-mobile-admin-dock-390.png) | 390px admin 的独立标题/关闭行、第二行会话控件与不重叠 tabs |

浏览器验收还发现并修复了两个原型自身问题：member 页误显示 Dock 关闭按钮；confirmed CSS 选择器未匹配实际 `data-request-status`。第二轮修复了 prompt 冻结 base、回放顺序、prepare 权限、通用 switch target、session 隔离与 409 快照更新。第三轮进一步拆分 immutable hash/status/key 与 pending-only preflight，补 confirmed hash/owner/key 反例，统一 session/Home/target 的 switch 身份，并修复 390px admin 的真实点击遮挡。每轮均重跑交互检查，最终 15 张图片已重新逐张检查。

## Quality Impact

### 本阶段实际验证

- 只有本目录 HTML/README/PNG 新文件；无生产运行面变化。
- 真实 Chromium/Playwright 覆盖上述 30 组交互、权限、竞态、焦点、390px 溢出与实际命中/点击检查；离线无网络副作用。
- 对 review 的每个 P1/P2/P3 均有可复现浏览器回归：prompt 冻结 base、confirmed→generation 推进→同 key 回放、confirmed+hash mismatch、wrong key、wrong owner、回放撤权、viewer/权限失败 prepare 双层拒绝、B→原 Home 与不同 Home→同 target 的身份派生、第二 session 禁止混用、version/hash 409 后实际快照变化、390px admin 命中与真实关闭/重开。
- 文档核查把现行行为与建议契约分开，特别标出 node code/shared material/skill 现有保存入口不能直接等同于新 target CAS。

### 生产实现必须新增的门禁

- **后端契约与 PostgreSQL**：严格 union/`extra=forbid`、canonical payload+target hash、TTL、不可变 intent、同 user/target/kind/key 幂等、request version CAS、业务 base CAS、并发双确认、租约恢复、取消/过期终态。
- **权限与安全**：viewer/editor/global admin、#1636 新创作 kind 的 request-owner confirm/replay 收紧、non-member/unknown 同形 404、确认前撤权/降级、scoped/full-session/API token 隔离、CSRF、skill owner、IDOR/confused deputy、secret 与本地元数据裁剪。所有 request/rejected confirm 用爆炸替身证明业务 service、DB、S3、local git/filesystem 零调用；现有 kind 不随新创作实现暗中收紧。
- **故障注入**：五类业务 service 的 preflight、执行后回执失败、重复/崩溃恢复；local commit 与 staged swap 必须区分未接受和已接受，未知结果保持 confirming，不靠重试猜身份。
- **Frontend Vitest**：五类 DTO 摘要、BFF 权威快照、viewer 禁用、慢/错误/空权限、hash/target/TTL 文案、双 confirm、busy Escape/backdrop、焦点恢复与长 token。
- **真实隔离 E2E**：同一 session 读 A → B 草稿，五类回执不发布；prompt 必须实测创建 base=7、确认前推进 8、preflight 与 execute 均拒绝且不写；confirmed 后在 generation 推进/撤权下分别验证原回执恢复与零新增效果；Home switch 的 token/runtime 代次、任意合法 target 与不同 session 状态隔离；撤权/降级/竞态/幂等；admin Dock 与 member 页、390px、长名称、键盘。沿用现有 `quality-gate` 与 PostgreSQL lanes，不以 HTML 检查替代生产测试。
- **对抗评审**：原 reviewer `agent-382` 先复验本轮全部 finding 与证据；生产实现另按 IDOR、撤权、payload/hash 篡改、双确认、local repo 恢复、token/runtime 代次做独立攻击面复验。维护者确认原型后才排生产实现。
