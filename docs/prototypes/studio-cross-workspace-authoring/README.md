# Studio 任务式跨 Workspace 创作原型（#1636 / #1639）

状态：**已修复原 reviewer 对 `339e52d7150b3ed8d379b37f3764f87519b73476` 的会话守卫与移动顶栏两项 P2，等待原 reviewer `agent-384` 复验；维护者确认前不进入生产实现**。本目录只有离线 HTML、可复现 Playwright 检查、设计/现状说明和最终截图；不修改生产 UI、API、MCP、schema/migration，不开 PR、不 push。

- 跨 Workspace 原 issue：[#1636](https://github.com/LuciusCao/agent-legion/issues/1636) 与 [最新维护者反馈](https://github.com/LuciusCao/agent-legion/issues/1636#issuecomment-7683481620)。
- 确认交互治理：[#1639](https://github.com/LuciusCao/agent-legion/issues/1639) 与 [最新维护者反馈](https://github.com/LuciusCao/agent-legion/issues/1639#issuecomment-7683481192)。
- 安全协议现状：[studio-agent-cross-workspace-access.md](../../architecture/studio-agent-cross-workspace-access.md)。
- 本轮复验基点：`339e52d7150b3ed8d379b37f3764f87519b73476`；真实组件盘点基于该 worktree 当前源码，当前分支在其上修复全入口会话守卫和移动顶栏。

## 打开与复现

直接打开离线页面：

```bash
open docs/prototypes/studio-cross-workspace-authoring/index.html
```

从本 worktree 根运行真实 Chromium 回归并重新生成最终截图：

```bash
node docs/prototypes/studio-cross-workspace-authoring/verify.mjs
```

HTML 内联全部样式、SVG 和脚本，无构建、无外部字体、无网络请求。所有 Workspace、用户、版本、内容和结果都是虚构数据。页面默认只显示产品体验；角色、竞态、权限异常和离线安全控制收在产品区域之后的「原型演练与离线安全检查」中，默认收起。除明确命名为 `16-offline-security.png` 的演练区图片外，最终图片均只截取 `#product`，不包含演练控件。

## 信息架构：任务先行，Agent 组织内容

维护者否决的「定向保存内容」下拉框已彻底删除，不是改标签或换默认值。建议卡中没有任何 Workflow/代码/Prompt/Skill/材料类型选择器，也没有替代它的分段表单。

正常任务只有一个层次：

1. **用户说任务**：「把『课程制作』的已发布流程移植到『视频i18n』，先保存，不要发布。」来源、去向和发布边界来自这句明确任务；若去向不清楚，Agent 应在对话中追问，不能在建议卡里增加目标或资源类型表单。
2. **Agent 给完整建议**：卡片标题直接是「保存到 视频i18n」，按用户的移植任务一起列出流程与节点、节点代码/提示词/配置、Skill 和共享参考文件。用户不需要理解内部 action union。
3. **风险在具体内容旁边表达**：同名未发布草稿会被覆盖、已发布版本不变；密钥值不复制；固定版本的 Skill 节点不变，跟随最新版本的节点以后运行时使用新版本。
4. **用户核对具体内容**：「查看变更」打开完整 diff，包含流程结构、Prompt 新旧内容、配置迁移和 Skill/参考文件变化。
5. **一次确认保存**：卡片主按钮就是「保存草稿」。点击后只出现一个简洁 Dialog，用一句话说明保存去向、覆盖范围以及不会发布/运行；再点一次「保存草稿」完成。
6. **原位置反馈结果**：卡片和现有后台任务区域显示保存结果；刷新后同一建议保持完成态，不产生第二份效果。

保存与发布在同一消息流中明确分开：跨 Workspace 卡只提供「保存草稿」；后续 Workflow 卡分别提供「保存 Workflow 草稿 / 发布 Agent 建议」，代码卡分别提供「保存代码草稿 / 发布代码」。Workflow/代码发布入口始终可见，但必须等对应草稿保存成功后才能执行，且每次发布都独立打开同一个一次确认 Dialog。保存不会显示成已生效或已发布。

默认使用真实 admin Studio 载体：画布保留人工「发布新版本」，Agent Dock 直接展示上述动作卡。桌面初始视口定位到当前待决策内容，并通过浏览器坐标断言保证移植卡标题、跨 Workspace 保存、Workflow 保存/发布和代码保存/发布都在消息可视区内；不需要打开演练控制或选择业务场景。Prompt 运行配置与发布清单也以同层级对话卡直接呈现，不用 dropdown 替代入口。

正常产品区域不展示 `effective_role`、request ID、hash、base、payload、confirmation key、Target、Home 状态机或审计字段。权限只用「可编辑 / 仅查看 / 无法访问」等用户语言；撤权后的 `role=null` 在建议摘要、结果和按钮原因中统一为「无法访问」，只有 viewer 表达为仅查看。内部身份仍可由离线检查读取 DOM 数据属性，以验证 UI 简化没有削弱安全契约；这些属性不作为产品内容渲染。

## 原型操作路径

### 默认主路径

1. 打开页面即为「课程制作 → 视频i18n」移植对话，无需先切换演示场景。
2. 点击「查看变更」读取具体内容；Escape 或「返回建议」关闭，焦点返回原按钮。
3. 点击「保存草稿」，在唯一 Dialog 中核对一句明确说明，再点「保存草稿」。
4. 观察卡片完成态、结果提示和后台任务记录；刷新后重复点击仍只有一份效果。
5. 如需发布当前创作 Workspace 的 Workflow，先在同消息的 Workflow 卡保存草稿，再点「发布 Agent 建议」并独立确认；代码同样先保存代码草稿，再点「发布代码」。人工画布入口与 Agent 发布共享 active revision、完成结果和幂等效果。

### 取消、键盘与移动端

- 「取消」、Escape 和 backdrop 都是零效果取消，关闭后焦点回到触发按钮。
- Tab/Shift+Tab 圈定在 Dialog 内；在途时禁用确认和取消，并阻止 Escape/backdrop 关闭。
- 三个页签支持左右方向键、Home、End。
- 390px 下主按钮与 Dialog 操作均为至少 44px 高；回归使用真实点击与 `elementFromPoint` 命中检查，不只修改 viewport 或截图。
- 移动标题栏使用不可收缩的两行网格，会话/Agent 选择器与 tabs 按正常文档流排列；几何断言要求标题行及两个选择器的底边均不超过 tabs 顶边。admin、member、viewer 都执行真实 tap、焦点、Agent 切换和对应 Dialog 路径，admin/member 还覆盖会话往返。
- 破坏性重置仍在同一个 Dialog 内勾选明确影响后才可执行，不增加第三层确认。

### 内容变化、错误与权限

- 「内容刚被他人更新」：首次确认零写入；原 Dialog 展示最新权威变更和需要重新确认的自然语言说明。再次确认只执行更新后的建议。内部替代 intent 的 ID/hash/base/canonical payload 均变化，用户不接触这些字段。
- **最新内容只有一个事实来源**：`MIGRATION_CONTENT` 同时驱动建议卡、Dialog、最新 diff、完成结果和内部子 intent；默认仍为 5 节点/4 连接，并入「字幕长度检查」后全部为 6 节点/5 连接。`MANIFEST_CONTENT` 同时驱动清单预览、Dialog、结果和 Toast；默认保留 3 个输出的旧版截图语义，409 后则全部一致为 4 个输出并包含「审核摘要.md」。两条完整路径均有端到端回归。
- 「暂时操作失败」：建议、当前内容和未发送输入保留，明确本次没有执行的效果，不出现 500、协议状态或重放动作。重试提示引用当前 Dialog 的真实按钮：Workflow 发布为「发布新版本」，Home 切换为「切到这里创作」，保存类操作才使用「保存草稿 / 保存清单」等动作。
- 「编辑权限被移除 / 降为仅查看」：本次零写入，提示自然语言结果，后续保存入口禁用并说明一致原因。
- viewer 可以查看变更与已发布内容，但不能保存或切换创作 Workspace；界面不出现 `viewer` / `effective_role` 标签。
- 权限加载中、读取失败或没有可访问目标时暂停写入；权限读取失败提供「重新读取权限」。

### 新对话与已有会话隔离

默认「＋ 新对话」是真实可用的最小原型路径：点击后进入空白新会话，当前可见消息和 composer 为空，旧移植建议、未确认入口、后台任务和完成结果均不出现在新会话中。新会话可以直接输入并发送新的任务说明。

顶栏「选择会话」可在原会话与新会话之间往返；各自的消息、composer、Agent 选择、当前创作 Workspace、权限异常、后台结果与 runtime generation 分别保存和恢复。新会话切换 Home 不改变原会话 Home，刷新后也保持隔离。

每张消息流动作卡及其按钮都显式绑定所属 session 与具体 suggestion；移植、Workflow、代码、Prompt、清单分别使用自己的内容身份，不共用一个 migration 开关。公共打开、确认和最终执行路径都会重新检查当前会话、卡片可见性/归属及对应业务前置条件。对抗回归强制启用并触发新会话中全部隐藏保存、发布、Prompt、清单按钮，逐一确认任何意外打开的 Dialog，并验证攻击零效果；另覆盖确认前隐藏卡片和 busy 执行中隐藏卡片。返回原会话后，已保存的 Workflow/代码仍可正常独立发布。

### 当前创作 Workspace 与切换

产品文案把内部 Home 表达为「当前创作 Workspace」，列表动作是「切到这里创作」。切换仍需一次确认，并明确：

- 当前对话、Agent 选择和未发送输入保留。
- 已经提出的「保存到 视频i18n」建议去向不变；已有 intent 的 origin Home、target 和身份不因切换被重写。
- 切换本身不保存、不发布、不运行。
- 往返后再次切到同一 Workspace 是一次新的合法切换，使用新代次；同一 intent 的双击/刷新仍恢复原结果。
- 只有可编辑的 Workspace 可以切换；仅查看 Workspace 仍可读取授权内容。

### 其他 #1639 业务入口

Prompt「保存并生效」与发布清单「保存清单」直接显示在同一 Agent 消息流的后续建议卡中，分别保留即时生效和全量保存语义。草稿重置保留在真实 Studio 画布的版本历史操作区。所有入口都复用同一动作卡层级与 `actionDialog`，不存在「当前 Studio 操作」或业务场景切换。演练区只改变身份、权限和执行时异常，不承担业务入口。

## 真实生产盘点

以下是当前真实源码的读取结果；「原型建议」不被描述为已经上线的能力。

| 操作族 | 真实现状 | 代码证据 |
| --- | --- | --- |
| Workflow 人工发布 | Studio 左浮岛「发布」调用 `requestPublish()`，冻结审阅 YAML 后打开 `WorkflowPublishReviewDialog`；确认后走现有发布与结果反馈 | [StudioCanvasIslands.tsx](../../../frontend/src/features/workflowStudio/shared/StudioCanvasIslands.tsx#L148-L163)、[useWorkflowStudioActions.ts](../../../frontend/src/features/workflowStudio/shared/useWorkflowStudioActions.ts#L96-L151)、[WorkflowPublishReviewDialog.tsx](../../../frontend/src/features/workflowStudio/validation/WorkflowPublishReviewDialog.tsx#L14-L85) |
| Agent 发起 Workflow 发布 | 已与人工发布共享 `WorkflowPublishReviewDialog` 和 compare summary；在途禁用确认/取消，成功后进入现有反馈 | [AgentPublishRequestDialogView.tsx](../../../frontend/src/features/workflowStudio/shared/AgentPublishRequestDialogView.tsx#L7-L54) |
| Agent Workflow 草稿卡与 diff | 真实卡片已有「查看 diff」，diff 对比草稿与 active revision；本原型沿用“先读具体内容再决定”的方向，但跨 Workspace 主按钮是保存草稿 | [WorkflowStructureCard.tsx](../../../frontend/src/features/workflowStudio/chat/WorkflowStructureCard.tsx#L22-L117)、[WorkflowDraftDiffDialog.tsx](../../../frontend/src/features/workflowStudio/chat/WorkflowDraftDiffDialog.tsx#L19-L109) |
| 节点代码保存 | 编辑器「保存草稿」直接 PUT；成功 Toast 并回填草稿身份；没有保存确认 Dialog | [WorkflowNodeCodeEditor.tsx](../../../frontend/src/features/workflowStudio/code-editor/WorkflowNodeCodeEditor.tsx#L14-L64)、[WorkflowNodeCodeSection.tsx](../../../frontend/src/features/workflowStudio/code-editor/WorkflowNodeCodeSection.tsx#L99-L130) |
| 节点代码发布 | Inspector 和 Agent 代码草稿卡直接 POST 发布端点，携带 `expected_hash`；成功 Toast/内联结果，没有统一确认 Dialog | [WorkflowNodeCodeSection.tsx](../../../frontend/src/features/workflowStudio/code-editor/WorkflowNodeCodeSection.tsx#L132-L156)、[EntityDraftPublishButtonView.tsx](../../../frontend/src/features/workflowStudio/chat/EntityDraftPublishButtonView.tsx#L3-L32) |
| 节点代码破坏性操作 | 「回落内置」仍是行内二步确认；重置草稿/采用历史版本仍有 `window.confirm` | [WorkflowNodeCodeActions.tsx](../../../frontend/src/features/workflowStudio/code-editor/WorkflowNodeCodeActions.tsx#L48-L103)、[WorkflowRevisionSelect.tsx](../../../frontend/src/features/workflowStudio/shared/WorkflowRevisionSelect.tsx#L75-L79)、[WorkflowStudioReadOnlyActions.tsx](../../../frontend/src/features/workflowStudio/shared/WorkflowStudioReadOnlyActions.tsx#L12-L45) |
| Prompt / 运行配置 | Inspector 的 Prompt 编辑写当前草稿；「保存运行配置」直接调用运行通道，立即对新执行生效、追加配置版本，不创建 Workflow revision。Agent 运行配置卡的「应用并生效」也进入该通道 | [WorkflowNodeRuntimeChannelSection.tsx](../../../frontend/src/features/workflowStudio/inspector/WorkflowNodeRuntimeChannelSection.tsx#L477-L501)、[useStudioRuntimeChannel.ts](../../../frontend/src/features/workflowStudio/shared/useStudioRuntimeChannel.ts#L143-L176)、[RuntimeConfigCard.tsx](../../../frontend/src/features/workflowStudio/chat/RuntimeConfigCard.tsx#L71-L105) |
| 发布清单保存 | 「保存发布清单」直接全量 PUT，绑定 `expected_revision`；成功 Toast。冲突后打开专用 Dialog 提供最新清单；保存前没有统一确认框 | [ReleaseManifestEditor.tsx](../../../frontend/src/components/settings/ReleaseManifestEditor.tsx#L91-L114)、[保存入口](../../../frontend/src/components/settings/ReleaseManifestEditor.tsx#L256-L266)、[冲突 Dialog](../../../frontend/src/components/settings/ReleaseManifestEditor.tsx#L279-L299) |
| Agent 跨 Workspace 现有 action | release/Share/Run pending 卡仍展示 hash/key/角色，并提供「完整会话确认 / 重复确认」等协议入口；这是 #1639 要治理的现实现状 | [StudioAgentActionRequestCard.tsx](../../../frontend/src/features/workflowStudio/chat/StudioAgentActionRequestCard.tsx#L182-L268)、[StudioAgentConfirmationDialog.tsx](../../../frontend/src/features/workflowStudio/chat/StudioAgentConfirmationDialog.tsx#L38-L95) |
| #1636 新创作写入 | 生产 action union 尚无 Workflow/代码/Prompt/Skill/共享材料五类定向创作 kind；本原型只设计任务式 UI 与生产安全要求 | [现有 action union](../../../server/app/routes/studio_agent_action_request_contracts.py#L85-L104)、[安全协议现状](../../architecture/studio-agent-cross-workspace-access.md#L37-L48) |
| Home 切换 | 当前没有会话 Home 切换入口；session 创建时绑定 workspace/runtime。member 与 admin 仍使用各自真实 Studio 载体 | [StudioChat service](../../../server/app/studio_chat/service.py#L135-L188)、[StudioChatDock.tsx](../../../frontend/src/features/workflowStudio/chat/StudioChatDock.tsx#L23-L95) |
| 通用确认组件 | 已有 MUI `ConfirmDialog` 处理 busy/取消，但未覆盖上述 Studio 发布族；Workflow 另有更完整的 review Dialog | [ConfirmDialog.tsx](../../../frontend/src/components/ConfirmDialog.tsx#L23-L77) |

## 统一行为，保留真实业务差异

#1639 统一的是入口到确认再到结果的交互、视觉层级、焦点、取消、移动、在途、安全与幂等，不把每种业务强行套成「操作类型 / 来源 / 版本 / 影响范围」技术字段表。共享组件应接受自然的标题、业务说明、确认标签与可选业务内容，而不是要求用户阅读统一协议模型。

| 操作 | 自然业务文案必须表达的风险 | 确认后结果 |
| --- | --- | --- |
| 跨 Workspace 整套移植 | 保存到哪里、覆盖哪份未发布草稿、不会发布/运行；Skill 最新版本与敏感配置差异在具体建议中说明 | 草稿/本地 Skill 版本/参考文件的逐项权威结果；不宣称已发布 |
| Agent Workflow 草稿保存 | 只更新当前创作 Workspace 的未发布草稿，不改变已发布版本或运行任务 | 明确“尚未发布”，随后才允许发布该建议 |
| Workflow 人工 / Agent 发布 | 之后的新任务使用新版本；正在运行的任务保持原快照；不包含未选中的节点代码草稿 | 两个人工/Agent 入口共享同一个 active revision、完成回执和结果 |
| 节点代码保存草稿 | 只保存未发布代码，已发布代码与运行任务不变 | 草稿结果与版本历史；不显示“已生效” |
| 节点代码发布 | 之后的新执行立即使用；不创建 Workflow revision，不发布其他节点 | 代码发布结果与草稿状态收敛 |
| 人工 Prompt 运行配置 | 之后的新执行立即生效并留下配置记录；不创建 Workflow revision | 运行配置生效结果与版本历史 |
| Agent 跨 Workspace Prompt 草稿 | 只写目标未发布草稿，不改变 active 运行配置 | 明确“草稿已保存”，与人工即时生效区分 |
| 发布清单保存 | 全量保存并供之后发布使用；不改历史任务产物，不直接发布 Workflow/代码 | 最新清单与保存结果 |
| 当前创作 Workspace 切换 | 保留对话与未发送输入；已有建议去向不变；不保存、不发布、不运行 | 当前创作 Workspace 立即可见，新代次生效 |
| 重置草稿 | 明确丢弃哪些未发布修改、保留哪些历史 | 重置结果与可恢复历史入口 |

## 保留的生产安全契约（#1636）

UI 简化不削弱以下要求。内部标识进入服务端审计/日志或专用调试面，不成为用户动作或正常对话内容。

### 任务建议与不可变 intent

- Agent 根据用户任务生成具体写入计划，用户不选择资源类型。一个任务建议可以组织多类内容；内部仍须展开为 `workflow_draft_save` / `node_code_draft_save` / `node_prompt_save` / `skill_version_save` / `shared_materials_save` 等具体、不可变的子 intent，不能用模糊的通用写入绕过各类资源校验。
- 每个子 intent 的 ID/hash 绑定 session、origin Home、具体 kind、显式 target、冻结 base 与 canonical payload。任务卡的目标来自用户明确任务或对话澄清；后续 Home 切换不重写已有 intent。
- scoped Agent 只能创建 pending intent，不能直接执行业务写入；只有当前 full-session human 确认后才调用现有业务 service。
- 创建按 user/target/kind/idempotency key 幂等，同 key 不同 payload 返回 409。多内容建议若在生产中支持一次确认，必须先定义整组预检、逐项执行、部分失败和结果回执边界；不能用一个成功 Toast 掩盖部分失败。本原型只演示整组预检后全部成功的正常路径，以及首次内容 409 时零写入。
- 新创作 kind 的 confirm/replay 必须增加 `requested_by == 当前用户` 校验。当前 base `confirm()` 只有 authorize + key/CAS，owner 检查在 `get()`；见 [confirm](../../../server/app/services/studio_agent_action_requests.py#L399-L416) 与 [get](../../../server/app/services/studio_agent_action_requests.py#L193-L201)。这是新增收紧，不是现有能力。
- 现有 release/Share/Run kind 不因新创作实现而暗中追加 owner-only confirm/replay；如需全量收紧，另立安全变更与兼容评审。

### Hash、CAS、TTL、confirmed 校验与一次执行

- 生产身份使用 SHA-256；原型里的 `seededHash` 只是确定性离线替身，不是密码学实现。
- TTL 保持默认 3600 秒、允许 60–86400 秒。确认使用 payload hash、request version CAS、confirmation key、稳定业务幂等身份与租约恢复。
- 当前身份/权限先通过；新创作 kind 再执行新增 owner 校验；immutable payload hash、request status 与相同 confirmation key 均必须校验。持久化查询继续先比较 payload hash，再处理 confirmed/key 回放，见 [生产 CAS 顺序](../../../server/app/jobs/queries/studio_agent_action_requests.py#L136-L141)。
- 只有通过全部校验的同 key confirmed 回放才恢复原 result。Hash mismatch、wrong key、wrong owner 都拒绝，不恢复原回执、不新增效果。
- 双击、跨 tab、刷新和恢复不得双写。业务执行后的回执失败保留 confirming 并恢复；local git/filesystem 可能已经提交/替换时不得按纯 preflight 重试。
- 撤权/降级仍拒绝回放，但不抹掉原回执、不新增业务效果。每次读取与确认实时重查当前角色；non-member/unknown 同形 404，viewer 只读。

### 各资源 base 与 409 恢复

- `workflow_draft_save`：冻结 `base_generation`，复用 Workflow 草稿 CAS；stale base 返回当前权威状态。
- `node_prompt_save`：immutable action 必须携带调用方给定的 `expected_base_generation`，preflight 与实际 execute 都使用该值。现行 `save_node_prompt` 在 [168-174](../../../server/app/services/node_prompt_preview.py#L168-L174) 读取当前 generation，再在 [207-208](../../../server/app/services/node_prompt_preview.py#L207-L208) 使用刚读到的值 CAS；现签名不能直接满足冻结 base 要求。生产必须让下游接收调用方 base，不得重读后顺带接受新 base；回归需实测 7→8 时 preflight/execute 均拒绝且草稿不变。
- `node_code_draft_save`：补调用方 expected draft hash/CAS，不能只靠 request row version。
- `skill_version_save`：校验 expected HEAD/tag，只创建 target 本地版本，不改 DB skill lock、不 re-pin/relock。已 pin 节点继续使用 locked commit；`latest`/空 ref 节点下一次 dispatch 解析新 HEAD。生产语义见 [skill_editing.py](../../../server/app/services/skill_editing.py#L17-L35)。
- `shared_materials_save`：绑定 expected 全量快照 hash/generation，保留全量预检与 staged swap，不自动传播。
- 单纯 row version 漂移时，权威重读可更新 version 与确认身份，immutable payload hash 不变。实际内容 hash 变化时旧 intent 不可原地修改；Agent 必须基于最新权威内容创建替代 pending，再经一次人工确认。
- UI 只呈现最新权威内容、具体变化与重新确认。离线回归已验证内容更新前后的 ID/hash/base/canonical payload 全部变化。

### Workflow、Skill 与 Home 不变量

1. **人工/Agent Workflow 只有一个权威结果**：两个入口共享 target 的 active revision、内容 CAS、完成键与回执。同一 active 内容只能成功发布一次；双向入口都显示同一新 active 与完成结果，效果计数不重复。
2. **Skill latest 风险不能被抹平**：保存本地版本不修改已 pin 节点的 DB lock，也不自动 re-pin/relock；跟随 latest 的节点后续 dispatch 会使用新 HEAD，不能承诺所有现有节点版本不变。
3. **Home 新迁移使用新代次**：switch identity/hash 使用同一 `session + 当前 Home + runtime generation + target` 材料；完成态按该身份幂等，每次成功切换推进 generation，往返后的新迁移生成新 intent，旧代次不能继续写。
4. **已有请求 target 不变**：本原型在切换前后重开同一移植建议，ID/hash/origin Home/target 均保持一致；新对话、新 session 的状态不得串用。
5. **Home 切换不能只改 DB/UI**：生产必须撤销旧 scoped token、建立新 runtime/token 绑定，保证 ACP 历史不重复注入、旧 generation 不能再写。
6. **现有行为不回归**：release/Share/Run、Share source/target 角色与 Run 双门保持原行为；不改变 skill workspace 隔离或 secret/vault 边界。

## 最小生产分片建议

1. **任务建议模型**：先定义 Agent 从自然语言任务生成具体内容建议、同名冲突、敏感配置和整组结果的展示模型；禁止恢复内部类型选择器。
2. **共享确认骨架**：以 MUI Dialog 抽取统一焦点、在途、取消、双击和结果行为，输入是自然业务标题/摘要/按钮及可选 diff，不建立统一技术字段表。
3. **Workflow + Agent 发布**：以现行 `WorkflowPublishReviewDialog` 为基准迁移共享行为，保留 compare、stale、advisories 与现有结果反馈。
4. **节点代码、Prompt、清单与破坏性操作**：分别迁移，保留草稿/发布/即时生效/全量保存的真实差异与各自 CAS。
5. **#1636 定向写入与 Home**：后端安全分片独立落地，包括具体子 intent、新创作 owner 校验、Prompt 冻结 base、跨资源结果边界、token/runtime 代次和 session 隔离。

## 浏览器证据与最终截图

使用项目现有 **Playwright 1.61.1** 驱动真实 **Chromium 149.0.7827.55**，`file://` + `offline=true`。`verify.mjs` 的最终矩阵为 **30/30 通过**，`pageerror=0`、console error=0、无外部请求：

- 默认任务建议、具体 diff、一次确认、取消/Escape/backdrop、焦点恢复、双击、刷新幂等和后台结果。
- 正常消息流中的跨 Workspace 保存、Workflow 保存/发布、代码保存/发布、Prompt 与清单入口全部直达同一 Dialog；场景选择器已删除，默认视口对标题和五个主要保存/发布按钮执行实际可视坐标断言。
- 移植 409 的卡片/Dialog/diff/结果/刷新均为 6 节点、5 连接；清单 409 的预览/Dialog/结果/Toast 均为最新 4 个输出，内部 payload 同步变化。
- Workflow 发布与 Home 切换的暂时失败均使用当前真实动作名称，并通过取消后恢复路径；撤权/降级语义、viewer、权限 loading/error/empty 和长内容均有反例。
- Home 上下文保留、已有建议 target/身份不变、往返新代次与双击只推进一次。
- 新对话的空白态、消息/composer、任务结果、Home、会话往返与刷新隔离；全部隐藏保存/发布/Prompt/清单入口、确认前失效和执行中失效均零效果，原会话正常发布不回归。
- Workflow 草稿保存与人工/Agent 共享发布结果，代码保存后独立发布、两类操作的双击/刷新幂等、Prompt 即时生效、清单保存和破坏性选择。
- 390px 的真实点击/tap、焦点、横向溢出和 `elementFromPoint` 命中；admin/member/viewer 的选择器与 Dialog 路径、管理员 Dock 关闭/重开。
- 多内容建议内部五类 kind/base/payload，以及 confirmed 合法回放和 wrong-owner/hash/key 零新增效果。

旧表单版截图已删除。最终目录只保留以下 18 张图片；每张均已逐图检查。除 `16-offline-security.png` 明确只呈现独立演练区外，其余均只呈现产品区域：

| 文件 | 内容 |
| --- | --- |
| [`01-task-proposal.png`](screenshots/01-task-proposal.png) | 默认真实对话同时可见跨 Workspace 保存、Workflow 保存/发布与代码保存/发布 |
| [`02-task-changes.png`](screenshots/02-task-changes.png) | 流程、Prompt、配置、Skill 与参考文件的具体 diff |
| [`03-save-confirmation.png`](screenshots/03-save-confirmation.png) | 一句话说明去向、覆盖与不发布/运行的简洁 Dialog |
| [`04-save-result.png`](screenshots/04-save-result.png) | 原位置完成态、结果提示与后台任务计数 |
| [`05-workflow-publish.png`](screenshots/05-workflow-publish.png) | 从正常 Agent 动作卡独立确认 Workflow 发布及新任务/在途任务风险 |
| [`06-code-save.png`](screenshots/06-code-save.png) | 从正常代码动作卡保存草稿，不误称生效，随后才允许发布 |
| [`07-prompt-runtime.png`](screenshots/07-prompt-runtime.png) | Prompt 运行配置即时生效且不创建 Workflow 新版本 |
| [`08-manifest-save.png`](screenshots/08-manifest-save.png) | 默认 3 个输出的完整保存，保留旧版语义供对比 |
| [`09-home-switch.png`](screenshots/09-home-switch.png) | 「切到这里创作」、上下文保留与已有建议去向不变 |
| [`10-content-conflict.png`](screenshots/10-content-conflict.png) | 最新移植在卡片与 Dialog 中一致为 6 节点、5 连接 |
| [`11-permission-revoked.png`](screenshots/11-permission-revoked.png) | 撤权零效果，摘要、结果与按钮统一为「无法访问」 |
| [`12-viewer-readonly.png`](screenshots/12-viewer-readonly.png) | 「仅查看」权限与禁用操作 |
| [`13-mobile-proposal-390.png`](screenshots/13-mobile-proposal-390.png) | 390px 建议卡操作区，以及不与 tabs 重叠的会话/Agent 选择器 |
| [`14-mobile-confirmation-390.png`](screenshots/14-mobile-confirmation-390.png) | 390px 简洁 Dialog、焦点、44px 操作区与分行顶栏 |
| [`15-access-error.png`](screenshots/15-access-error.png) | 权限读取失败、写入暂停与恢复入口 |
| [`16-offline-security.png`](screenshots/16-offline-security.png) | 独立演练区的 confirmed 回放负例与零新增效果 |
| [`17-manifest-latest-result.png`](screenshots/17-manifest-latest-result.png) | 清单 409 后预览、结果和 Toast 一致为最新 4 个输出 |
| [`18-new-session.png`](screenshots/18-new-session.png) | 真实新建会话后的空白消息区、空 composer 与零后台任务 |

## Quality Impact

### 本阶段实际验证

- 改动仅在本目录：HTML、README、`verify.mjs` 与 18 张最终 PNG；无生产运行面变化。
- Playwright 覆盖真实主路径与所有要求的异常/权限/移动场景；截图按最终状态重新生成并逐张验收。
- README 将真实现状、任务式 UI 建议与新增后端安全要求分开；协议负例只存在于独立离线演练区和检查脚本。

### 生产实现门禁

- 共享组件 Vitest 覆盖自然业务文案、busy、双击、取消、Escape/backdrop、焦点恢复、长内容和移动布局；消息流动作必须绑定各自 session + suggestion，并在 open/confirm/execute 重验归属与有效性。
- 各操作族保留现有 API 鉴权、hash/CAS/TTL、业务幂等与结果反馈；新创作 kind 增加 owner confirm/replay 收紧。
- 真实 PostgreSQL/前端 E2E 覆盖内容变化、替代 intent、跨 tab/刷新、崩溃恢复和零副作用拒绝；local repo/文件系统必须做故障注入。
- 多内容一次确认必须实测整组预检、逐项结果与部分失败表达；不能以单一成功结果吞掉子项失败。
- Home switch 必须验证 token/runtime 代次、不同 Home→同 target、不同 session 状态隔离；不能只测 UI 标签变化。
- reviewer `agent-384` 对当前修复版做对抗复验；维护者确认本修订版后才进入生产实现。
