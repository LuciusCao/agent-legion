# Studio 统一确认交互原型（#1639 / #1636）

状态：**已按维护者意见改为简洁统一确认路径，等待原 reviewer `agent-382` 复验；维护者需要再次确认修订版后才进入生产实现**。本目录只有离线 HTML、可复现浏览器检查脚本、设计/现状说明与最终截图；不修改生产 UI、API、MCP、schema/migration，不开 PR、不 push。

- 治理 issue：[#1639](https://github.com/LuciusCao/agent-legion/issues/1639)。
- 跨 Workspace 原 issue：[#1636](https://github.com/LuciusCao/agent-legion/issues/1636) 与 [维护者最新评论](https://github.com/LuciusCao/agent-legion/issues/1636#issuecomment-7614106659)。
- 核查基点：`46d988f38f3b81ed0d06616a83fd6c7f449b7728`；当前分支在此后包含原型修订。
- 安全协议依据：[studio-agent-cross-workspace-access.md](../../architecture/studio-agent-cross-workspace-access.md)。

## 打开与阅读方式

```bash
open docs/prototypes/studio-cross-workspace-authoring/index.html
```

从本 worktree 根运行真实 Chromium 回归并重新生成最终截图：

```bash
node docs/prototypes/studio-cross-workspace-authoring/verify.mjs
```

HTML 内联全部样式、Material 风格 SVG 和脚本，无构建、无外部字体、无网络请求。所有 Workspace、用户、版本、内容和结果都是虚构数据。

页面顶部「用户与页面形态 / 当前 Studio 操作 / 执行时服务端变化 / Workspace 权限读取」和「离线安全回归」是**演示控制区**，用于切换测试场景，不属于拟上线 UI。下方 `Studio 统一确认原型` 才是维护者需要验收的界面。普通用户路径不使用协议调试按钮；wrong-owner/hash/key 负例只在离线安全层和 `verify.mjs` 中运行，不是正常 UI 操作按钮。

## 最终用户路径

所有受治理操作都遵循同一条路径：

```text
操作入口 → 同一视觉骨架的确认 Dialog → 确认执行一次 → 现有结果 / 任务中心反馈
```

- 入口直接打开 Dialog，不先“准备指令”，也不要求用户点击“完整会话确认”“幂等重放”或管理 request。
- Dialog 主文案只包含：目标 Workspace、操作类型、来源/版本摘要、影响范围与必要风险。
- 审计标识、内容校验值和确认身份若需展示，只能放在默认收起的「审计详情」中，不能占据主操作区。
- 取消、Escape、backdrop、双向 Tab、关闭后焦点恢复、在途防关闭/防重复提交保持一致。
- 内容变化时直接呈现“内容已更新，请查看最新内容并重新确认”和最新权威摘要；用户复核后确认最新内容，不接触 hash/key/CAS 操作。
- 已完成操作显示结果并防止同一内容再次执行。双击、在途重复点击、页面刷新后的重复提交均不得产生第二份效果。
- 破坏性操作仍在同一 Dialog 内显式勾选影响，不增加第三层确认。

## 真实生产盘点

以下均为对当前真实组件的读取结果，不把原型建议误写成现有能力。

| 操作族 | 现行入口、确认与结果 | 主要代码证据 |
| --- | --- | --- |
| Workflow 人工发布 | Studio 左浮岛 `发布` → `requestPublish()` 捕获审阅 YAML 并打开 `WorkflowPublishReviewDialog`；确认后调用现有 publish、打开变更反馈 | [StudioCanvasIslands.tsx](../../../frontend/src/features/workflowStudio/shared/StudioCanvasIslands.tsx#L148-L163)、[useWorkflowStudioActions.ts](../../../frontend/src/features/workflowStudio/shared/useWorkflowStudioActions.ts#L96-L151)、[WorkflowPublishReviewDialog.tsx](../../../frontend/src/features/workflowStudio/validation/WorkflowPublishReviewDialog.tsx#L14-L85)、[WorkflowStudioLayoutDialogs.tsx](../../../frontend/src/features/workflowStudio/shared/WorkflowStudioLayoutDialogs.tsx#L15-L28) |
| Agent 发起 Workflow 发布 | 已与人工发布共享 `WorkflowPublishReviewDialog` 和 compare summary；Agent 请求经后端确认端点，确认/取消在途时禁用；成功后进入现有变更/Toast 反馈 | [AgentPublishRequestDialog.tsx](../../../frontend/src/features/workflowStudio/shared/AgentPublishRequestDialog.tsx#L12-L49)、[AgentPublishRequestDialogView.tsx](../../../frontend/src/features/workflowStudio/shared/AgentPublishRequestDialogView.tsx#L16-L34) |
| 节点代码保存 | 编辑器的「保存草稿」直接 PUT；成功 Toast + 回填草稿身份；没有保存确认 Dialog | [WorkflowNodeCodeEditor.tsx](../../../frontend/src/features/workflowStudio/code-editor/WorkflowNodeCodeEditor.tsx#L14-L64)、[WorkflowNodeCodeSection.tsx](../../../frontend/src/features/workflowStudio/code-editor/WorkflowNodeCodeSection.tsx#L99-L126) |
| 节点代码发布 | Inspector 的「发布」和 Agent 代码草稿卡都直接 POST 发布端点，携带 `expected_hash`；成功 Toast/内联结果，没有统一确认 Dialog；无草稿身份时禁用 | [WorkflowNodeCodeSection.tsx](../../../frontend/src/features/workflowStudio/code-editor/WorkflowNodeCodeSection.tsx#L132-L156)、[EntityDraftPublishButton.tsx](../../../frontend/src/features/workflowStudio/chat/EntityDraftPublishButton.tsx#L40-L77)、[EntityDraftPublishButtonView.tsx](../../../frontend/src/features/workflowStudio/chat/EntityDraftPublishButtonView.tsx#L3-L32) |
| 节点代码破坏性回落 | 「回落内置」当前是行内二步确认；重置草稿/采用历史版本仍有 `window.confirm` | [WorkflowNodeCodeActions.tsx](../../../frontend/src/features/workflowStudio/code-editor/WorkflowNodeCodeActions.tsx#L48-L103)、[WorkflowRevisionSelect.tsx](../../../frontend/src/features/workflowStudio/shared/WorkflowRevisionSelect.tsx#L75-L79)、[WorkflowStudioReadOnlyActions.tsx](../../../frontend/src/features/workflowStudio/shared/WorkflowStudioReadOnlyActions.tsx#L12-L45) |
| 节点 Prompt / 运行配置 | Inspector 的 Prompt 编辑写当前草稿；「保存运行配置」直接调用运行通道，立即对新执行生效、追加配置版本，不创建 Workflow revision。Agent 运行配置卡的「应用并生效」也直接进入该通道；顶栏 runtime-only 操作则可复用 Workflow 确认框的 `createsRevision=false` 形态 | [WorkflowNodeRuntimeChannelSection.tsx](../../../frontend/src/features/workflowStudio/inspector/WorkflowNodeRuntimeChannelSection.tsx#L477-L501)、[useStudioRuntimeChannel.ts](../../../frontend/src/features/workflowStudio/shared/useStudioRuntimeChannel.ts#L143-L176)、[RuntimeConfigCard.tsx](../../../frontend/src/features/workflowStudio/chat/RuntimeConfigCard.tsx#L95-L105)、[WorkflowPublishReviewDialog.tsx](../../../frontend/src/features/workflowStudio/validation/WorkflowPublishReviewDialog.tsx#L48-L82) |
| Prompt 预览 | 平台 Prompt 与自定义编辑在内容面板内，无独立确认组件；它本身不是保存按钮 | [WorkflowPromptPreviewPanel.tsx](../../../frontend/src/features/workflowStudio/inspector/WorkflowPromptPreviewPanel.tsx#L9-L20)、[WorkflowNodePromptEditor.tsx](../../../frontend/src/features/workflowStudio/inspector/WorkflowNodePromptEditor.tsx#L18-L74) |
| 发布清单保存 | 「保存发布清单」直接全量 PUT，绑定 `expected_revision`；成功 Toast。冲突发生后再打开专用 Dialog，提供采用最新清单；保存前没有统一确认框 | [ReleaseManifestEditor.tsx](../../../frontend/src/components/settings/ReleaseManifestEditor.tsx#L91-L114)、[保存入口](../../../frontend/src/components/settings/ReleaseManifestEditor.tsx#L256-L266)、[冲突 Dialog](../../../frontend/src/components/settings/ReleaseManifestEditor.tsx#L279-L299)、[只读权限](../../../frontend/src/components/settings/ReleaseManifestSection.tsx#L42-L69) |
| Agent 跨 Workspace 现有 action | 当前 release/Share/Run pending 卡通过 `StudioAgentConfirmationDialog` 展示 hash/key/角色，并提供“完整会话确认/重复确认”等协议化入口；这正是 #1639 要收敛的 UI | [StudioAgentActionRequestCard.tsx](../../../frontend/src/features/workflowStudio/chat/StudioAgentActionRequestCard.tsx#L200-L268)、[StudioAgentConfirmationDialog.tsx](../../../frontend/src/features/workflowStudio/chat/StudioAgentConfirmationDialog.tsx#L38-L95) |
| #1636 新定向创作 | 当前生产 union 尚无 Workflow/代码/Prompt/skill/共享材料五类定向创作 kind；本原型只设计其 UI 与安全契约 | [studio-agent-cross-workspace-access.md](../../architecture/studio-agent-cross-workspace-access.md)、[现有 action union](../../../server/app/routes/studio_agent_action_request_contracts.py#L85-L104) |
| Home 切换 | 当前没有会话 Home 切换入口；session 创建时绑定 workspace/runtime，现有读取继续校验 session workspace | [StudioChat service](../../../server/app/studio_chat/service.py#L135-L188)、[StudioChatDock.tsx](../../../frontend/src/features/workflowStudio/chat/StudioChatDock.tsx#L68-L73) |
| 通用确认组件 | 已有 MUI `ConfirmDialog` 处理 busy/取消，但并未统一上述 Studio 发布族；Workflow 另有更完整的 review Dialog | [ConfirmDialog.tsx](../../../frontend/src/components/ConfirmDialog.tsx#L23-L77) |

## 统一骨架与业务差异

统一的是入口、Dialog 结构、键盘/移动行为、在途与结果反馈；不机械合并业务动作。

| 操作 | Dialog 必须清楚表达的风险 | 确认后反馈 |
| --- | --- | --- |
| Workflow 人工 / Agent 发布 | 创建新的 active revision；新任务使用新版本；在途任务保持快照；不包含未选中的节点代码草稿 | 现有变更反馈 + 结果 Toast；同一建议不重复发布 |
| 节点代码保存草稿 | 只保存未发布草稿，之后仍需独立发布 | 草稿结果 + 版本历史；不能显示“已生效” |
| 节点代码发布 | 发布后新执行立即使用；不创建 Workflow revision，不发布其他节点 | 现有代码结果 Toast + 草稿状态收敛 |
| 人工 Prompt 运行配置保存 | 立即对新执行生效并追加配置版本；不创建 Workflow revision | 现有运行配置生效反馈与版本历史 |
| Agent 跨 Workspace Prompt 草稿 | 只写 target 的未发布草稿，不改变 active 运行配置 | 明确显示“草稿已保存”，与人工即时生效区分 |
| 发布清单保存 | 全量保存并作为后续发布依据；不改历史任务产物，不直接发布 Workflow/代码 | 现有清单内容 + 成功 Toast |
| 跨 Workspace Workflow/代码/Prompt/skill/共享材料写入 | 只保存到显式 target 的草稿/本地版本；不直接发布、不自动 relock/传播；Skill 已 pin 节点的 DB lock 不变，latest 节点后续 dispatch 跟随新 HEAD | 原位置结果 + 后台任务完成记录 |
| Home 切换 | 只改变后续对话默认 Home；保留上下文；已有操作 target 不变；不保存、不发布、不运行 | Home/角色立即可见，对话和未发送输入保留 |
| 重置草稿等破坏性操作 | 明确将丢弃的内容与保留的历史；在同一 Dialog 内勾选后才能确认 | 重置结果与可恢复的历史入口 |

## 原型操作路径

### 1. 默认 Workflow 发布

1. 默认 global admin，当前操作为「Workflow 发布」。
2. 点「发布新版本」直接打开 Dialog，核对目标、变更来源、`active v12 → revision v13` 与影响范围。
3. 「审计详情」默认收起。取消/Escape 不执行；确认后显示发布结果，后台任务增加完成记录。

### 2. 其余生产操作族

- 「当前 Studio 操作」分别选择节点代码保存、节点代码发布、Prompt 运行配置、发布清单、重置草稿；每个入口都打开同一骨架，风险文案按上表区分。
- Agent 对话卡可直接「发布 Agent 建议」，与 Workflow 人工发布共享版本/影响摘要。
- 「定向保存内容」可选择 Workflow 草稿、节点代码草稿、节点 Prompt 草稿、Skill 版本、共享材料，再点「保存到 Workspace B」；不先生成指令或操作内部请求。

### 3. 跨 Workspace 读取与 Home

1. 切换为 member editor，打开「Workspace 权限」。
2. 读取 Workspace A，查看 active Workflow、脱敏 `config/config_schema` 和 target-owned skill；secret 只显示 `secret_set`。
3. 点 B 的保存或切换入口，直接打开同一 Dialog。Home 切换后 42 条上下文、Agent 和未发送输入保留，已有创作操作仍指向 B。
4. 从 B 再切回原 Home 会生成独立 intent；每次成功切换都推进 runtime/session generation。migration→B→migration 后再次切 B 使用新代次，不被第一轮完成态永久禁用；同一 intent 的双击/刷新仍恢复原结果。`viewer` 的写入与 Home 切换按钮禁用，并显示需要编辑权限/只能查看的原因。

### 4. 异常、重复与破坏性

- 「内容已被他人更新」：首次确认不执行，展示最新权威摘要；点「确认最新内容」才执行一次。
- 「确认前撤权 / 降级为 viewer」：零业务效果，使用用户语言反馈，后续写入口禁用。
- 双击确认、刷新后的完成项重复点击均只有一份效果。
- 重置草稿必须勾选「丢弃当前未发布草稿」后才能确认，无第三层弹窗。

## 保留的后端安全契约（#1636）

UI 简化不削弱以下生产要求。内部标识可进入默认收起的审计详情或服务端日志，但不成为用户操作步骤。

本轮复验锁定四条生产不变量：

1. **Target-write 身份完整**：五类写入分别使用具体 kind；intent ID/hash 绑定 session、origin Home、kind、target、冻结 base 与 canonical payload。内容 409 后的替代 pending 必须采用最新 canonical payload/base 并获得新身份，不能沿用旧完成态。
2. **Workflow 发布只有一个权威结果**：人工与 Agent 入口共享 target 的 active revision、内容 CAS、完成键与回执。同一 active 内容只能成功发布一次；成功后两入口都显示同一新 active 与完成结果，效果计数不重复。
3. **Skill 风险按真实解析语义表达**：保存本地版本不修改已 pin 节点的 DB lock，也不自动 re-pin/relock；`latest`/空 ref 节点的后续 dispatch 会跟随新 HEAD，不能承诺现有节点版本全部不变。
4. **Home 新迁移使用新代次**：同一 intent 的双击/刷新幂等；每次合法的新迁移使用新的 runtime/session generation，往返后再次选择同一 target 不被旧完成态阻塞，旧代次不能继续写。

### 权限、不可变 intent 与一次执行

- 新 target 写操作仍由 scoped Agent 创建不可变 pending intent；scoped token 不直接执行业务写入。只有当前 full-session human 确认后才调用现有业务 service。
- `target_workspace_id` 显式且不可随 Home 改变；五类 `workflow_draft_save` / `node_code_draft_save` / `node_prompt_save` / `skill_version_save` / `shared_materials_save` 的具体 kind、canonical payload、target 与 base 共同参与 SHA-256 身份派生。创建按 user/target/kind/idempotency key 幂等，同 key 不同 payload 返回 409。
- TTL 保持默认 3600 秒、允许 60–86400 秒；确认使用 payload hash、request version CAS、confirmation key、稳定业务幂等身份与租约恢复。双击、跨 tab、刷新和恢复不得双写。
- 新创作 kind 的 confirm/replay 必须新增 `requested_by==当前用户` 校验。base 的 `confirm()` 当前只有 authorize + key/CAS，owner 检查在 `get()`，见 [confirm](../../../server/app/services/studio_agent_action_requests.py#L399-L416) 与 [get](../../../server/app/services/studio_agent_action_requests.py#L193-L201)。这是一项新增收紧，不是现有能力。
- 现有 release/Share/Run kind 不因新创作实现而暗中追加 owner-only confirm/replay；若需全量收紧，另立独立安全变更与兼容评审。
- 每次读取与确认实时重查当前角色；non-member/unknown 同形 404，撤权/降级立即生效。Viewer 只读，不能确认创作写入或修改会话 Home。

### Confirmed 回放与 preflight 分离

- 当前身份/权限先通过；新创作 kind 再执行新增的 owner 校验；immutable payload hash、request status 与相同 confirmation key 仍必须校验。
- 持久化查询继续先比较 payload hash，再处理 confirmed/key 回放，见 [生产 CAS 顺序](../../../server/app/jobs/queries/studio_agent_action_requests.py#L136-L141)。
- 只有通过上述校验的同 key confirmed 回放才直接恢复原 result。Hash mismatch、wrong key、wrong owner 都拒绝，不恢复原回执、不新增效果。
- `target base` 仅用于尚未接受的 pending 首次执行。首次保存推进 generation 后，合法 confirmed 回放仍恢复原回执，不因 base 已推进而失败。
- 撤权/降级仍拒绝回放，但不抹掉原回执、不新增业务效果。

### 各资源 base 与 409 恢复

- `workflow_draft_save`：冻结 `base_generation`，复用 Workflow 草稿 CAS，stale base 409 且返回当前权威状态。
- `node_prompt_save`：immutable action 必须携带 `expected_base_generation`，preflight 和实际 execute 都使用该值。现行 `save_node_prompt` 在 [168-174](../../../server/app/services/node_prompt_preview.py#L168-L174) 执行时读取当前 generation，再在 [207-208](../../../server/app/services/node_prompt_preview.py#L207-L208) 使用刚读到的值 CAS；现签名不能直接满足要求。生产必须让下游接收调用方 base，不得重读后顺带接受新 base。回归需实测 7→8 时 preflight/execute 均拒绝且草稿不变。
- `node_code_draft_save`：补调用方 expected draft hash/CAS，不能只靠 request row version。
- `skill_version_save`：校验 expected HEAD/tag，只创建 target 本地版本，不改 DB skill lock、不 re-pin/relock。已 pin 节点继续使用 locked commit；`latest` 节点下一次 dispatch 解析新 HEAD。生产语义见 [skill_editing.py](../../../server/app/services/skill_editing.py#L17-L25)。
- `shared_materials_save`：绑定 expected 全量快照 hash/generation，保留全量预检与 staged swap，不自动传播。
- 单纯 row version 漂移时，权威重读可更新 version 与确认身份，immutable payload hash 不变。实际内容 hash 变化时，旧 intent 不可原地修改；必须由 Agent 基于最新权威内容创建替代 pending，再经一次人工确认。
- UI 只呈现最新权威内容与“重新确认”，上述 hash/version/替代 intent 过程由系统完成。
- local git/filesystem 的执行后回执失败按未知结果保留 confirming 并恢复，不得把可能已经 commit/替换的操作当纯 preflight 重试。

### Home 与 session 隔离

- Switch intent identity/hash 使用同一 `session + 当前 Home + runtime generation + target` 材料，确认 key 绑定派生 identity；不同 Home 指向同一 target 也不得冲突。完成态按该身份幂等；每次成功切换推进 generation，往返后的新迁移生成新 intent，同一 intent 的双击/刷新仍恢复原回执。
- Home 切换不能只改 DB/UI：必须撤销旧 scoped token、建立新 runtime/token 绑定，并保证 ACP 历史不重复注入、旧 generation 不能再写。
- 不同 session 的消息、composer、Home、pending/完成结果必须分别加载与保存。当前原型未建模的第二会话明确不可选。
- 现有 release/Share/Run、Share source/target 角色与 Run 双门保持原行为；不改变 skill workspace 隔离或 secret/vault 边界。

## 最小生产分片建议

1. **共享前端骨架**：抽取 MUI `StudioActionConfirmDialog` 与在途/焦点行为，定义 target/kind/source/version/impact/risk/audit 的操作适配输入；不在此 PR 改业务权限。
2. **Workflow + Agent 发布**：以现行 `WorkflowPublishReviewDialog` 为基准对齐共享骨架，保留 compare、stale、advisories 和现有结果反馈。
3. **节点代码与 Prompt**：分别迁移保存草稿、代码发布、运行配置即时生效和 Agent 建议入口；风险文案按真实通道区分，不能统一成“已发布”。
4. **发布清单与破坏性操作**：把保存前确认、409 最新摘要、清空/重置的显式选择纳入同一骨架，保留 `expected_revision` 与现有冲突恢复。
5. **#1636 定向写入与 Home**：使用同一 UI 骨架，但后端安全分片独立落地；prompt 下游冻结 base、新创作 owner 校验、token/runtime 代次与 session 隔离都是生产必改项，不因 UI 复用而省略。

## 非目标

- 不取消人工确认，不开放 scoped token 直接写入，不把草稿与发布合并，不把人工运行配置保存误改成草稿。
- 不在一个 PR 中重写无关页面，不新增 Workspace drawer，不改变现有 Run/Share/release 业务语义。
- 不把内部 ID/hash/key/CAS/TTL 变成用户操作，不通过隐藏校验或禁用按钮替代服务端鉴权。
- 不开放 group skill 额外写权限、member 本地 staging、secret 明文/私有引用、本地路径或下载凭据。
- 不对全部既有 kind 暗中追加 owner-only confirm/replay；不在 UI 治理中暗改后端权限模型。

## 浏览器证据与最终截图

使用项目现有 **Playwright 1.61.1** 驱动真实 **Chromium 149.0.7827.55**，`file://` + `offline=true`。运行 `node docs/prototypes/studio-cross-workspace-authoring/verify.mjs` 可复现；最终完整矩阵 **31/31 通过**，`pageerror=0`、console error=0、无外部请求：

- Workflow、Agent、节点代码保存/发布、Prompt 运行配置、发布清单、五类跨 Workspace 写入、Home 切换均验证统一入口→Dialog→一次结果。
- 取消、Escape、backdrop、焦点圈定/恢复、双击、刷新后重复提交、409 最新摘要、撤权/降级、viewer 禁用原因均通过。
- 真实 390px 覆盖长内容、操作区、移动 Dialog，以及 admin 关闭/重开的 `elementFromPoint` 与实际点击。
- 权限 loading/error/empty、长名称、第二 session 隔离、脱敏读取和后台任务反馈均通过。
- 五类 target-write 的 kind/base/canonical payload 均进入独立 ID/hash；内容更新后的替代 pending 的 ID/hash/base/payload 全部变化，审计详情默认收起。
- 人工→Agent、Agent→人工两个方向都共享 active v13、CAS 与完成回执，任务效果不重复；Skill pinned/latest 文案与真实 dispatch 语义一致。
- migration→B→migration→刷新→B 可再次合法切换，新 intent 使用新 runtime generation；同一 intent 双击/刷新保持幂等。
- 离线安全层验证合法 confirmed 回放恢复原结果，wrong-owner/hash/key 全部拒绝且不恢复原回执、不新增效果；这些负例不进入正常操作路径。

旧协议版截图已删除，目录只保留以下最终简洁方案图片；全部已逐张查看：

| 文件 | 内容 |
| --- | --- |
| [`01-unified-workflow-publish.png`](screenshots/01-unified-workflow-publish.png) | Workflow 发布的统一确认骨架与版本风险 |
| [`02-unified-target-draft.png`](screenshots/02-unified-target-draft.png) | Agent 跨 Workspace 保存草稿，明确不发布/不运行 |
| [`03-unified-code-publish.png`](screenshots/03-unified-code-publish.png) | 节点代码发布，明确不创建 Workflow revision |
| [`04-unified-manifest-save.png`](screenshots/04-unified-manifest-save.png) | 发布清单全量保存与影响范围 |
| [`05-unified-prompt-save.png`](screenshots/05-unified-prompt-save.png) | Prompt 运行配置即时生效，区别于 Agent 草稿 |
| [`06-unified-home-switch.png`](screenshots/06-unified-home-switch.png) | Home 一键确认、角色、上下文保留与零业务写 |
| [`07-destructive-choice.png`](screenshots/07-destructive-choice.png) | 破坏性操作在同一 Dialog 内显式选择 |
| [`08-content-updated.png`](screenshots/08-content-updated.png) | 内容更新后的最新权威摘要与重新确认 |
| [`09-result-feedback.png`](screenshots/09-result-feedback.png) | 完成态、结果反馈与刷新后不重复执行 |
| [`10-viewer-readonly.png`](screenshots/10-viewer-readonly.png) | viewer 的只读权限与禁用操作 |
| [`11-mobile-dialog-390.png`](screenshots/11-mobile-dialog-390.png) | 390px 长内容 Dialog、焦点与操作区 |
| [`12-mobile-admin-390.png`](screenshots/12-mobile-admin-390.png) | 390px admin 独立关闭按钮与第二行会话控件 |
| [`13-long-content.png`](screenshots/13-long-content.png) | 长 Workspace 名称与长来源摘要自然换行 |
| [`14-access-error.png`](screenshots/14-access-error.png) | 权限读取失败、写操作暂停与恢复入口 |
| [`15-workspace-read.png`](screenshots/15-workspace-read.png) | 同 tab 读取 Workflow、脱敏配置与授权 skill |
| [`16-skill-version-risk.png`](screenshots/16-skill-version-risk.png) | Skill pinned 节点 lock 不变、latest 后续跟随新 HEAD 的风险说明 |
| [`17-offline-security.png`](screenshots/17-offline-security.png) | 演示区离线安全负例、零新增效果与正常界面隔离 |
| [`18-target-write-audit.png`](screenshots/18-target-write-audit.png) | 默认收起的审计详情展开后显示具体 kind/base 与 canonical payload |

## Quality Impact

### 本阶段实际验证

- 只有本目录 HTML、README、`verify.mjs` 与 18 张最终 PNG；无生产运行面变化，旧协议截图已清理。
- 真实 Chromium/Playwright 的 31 组检查覆盖所有操作族、权限、幂等、409、撤权、焦点、390px 溢出与实际 hit-test/点击，并覆盖本轮身份、共享发布、Skill 风险和 Home 新代次修复。
- README 将真实现状、共享 UI 建议和新增后端安全要求分开；wrong-owner/hash/key 仅由离线安全回归验证，维护者需再次确认修订版。

### 生产实现门禁

- 共享组件 Vitest 覆盖各操作适配、风险文案、默认收起审计详情、busy、双击、取消、Escape/backdrop、焦点恢复与长内容。
- 各操作族保留现有 API 鉴权、hash/CAS/TTL、业务幂等与结果反馈；新创作 kind 增加 owner confirm/replay 收紧。
- 真实 PostgreSQL/前端 E2E 覆盖内容变化、替代 intent、跨 tab/刷新、崩溃恢复和零副作用拒绝；local repo/文件系统必须做故障注入。
- Home switch 必须验证 token/runtime 代次、不同 Home→同 target、不同 session 状态隔离；不能仅测 UI 标签变化。
- 原 reviewer `agent-382` 先复验本修订版；生产实现仍需独立对抗复验，并等待维护者再次确认。
