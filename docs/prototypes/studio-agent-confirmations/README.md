# Studio 原对话操作确认原型（#1663）

状态：**等待用户整体验收；批准前不进入生产实现，也不合并**。本目录只有离线静态演示、可见性核验、浏览器检查和最终截图，不修改生产 UI、API、依赖、schema 或 migration。

本版只保留一条现有路径：

**Workspace B 原对话中的保存发布清单卡 → 现有统一确认 Dialog → 原对话原位置结果。**

不增加其他页面、跳转或任务入口。普通界面不展示 request ID、payload/hash、version、confirmation key 或 Home/Target 术语。

## 打开与复现

直接打开 [`index.html`](index.html)：

```bash
open docs/prototypes/studio-agent-confirmations/index.html
```

在已安装仓库前端依赖的 checkout 中运行验证并重新生成截图：

```bash
node docs/prototypes/studio-agent-confirmations/verify.mjs
```

脚本默认使用 `frontend/node_modules` 中的 Playwright 与 Vite。也可通过 `PLAYWRIGHT_MODULE`、`VITE_MODULE` 指定已有安装路径；生产源码仍从当前 worktree 加载。tower worktree 没有本地依赖时，可在验证期间临时链接同一基点的 `frontend/node_modules`，结束后删除链接。

页面只读取同目录 HTML/CSS/JavaScript，不发起外部请求、生产写 API 或真实 Agent 调用。所有 Workspace、用户、操作和结果均为通用虚构数据。

## 唯一人工验收路径

1. 默认位于 **Workspace B** 的「本地化发布准备」原对话。用户要求更新 **Workspace A** 的发布清单。
2. Agent 已在同一消息流中生成「保存发布清单」卡，明确显示“保存到 Workspace A”、两个发布输出和“待确认”。无需离开这个对话。
3. 点击现有动作「保存清单」，打开现有统一确认 Dialog。Dialog 沿用生产文案：把两个发布输出完整保存到 Workspace A，供之后发布使用，不直接发布 Workflow 或代码。
4. 确认后 Dialog 关闭，同一卡片在原位置变为“已完成”，显示保存结果。重复读取、重复确认或刷新不会生成第二份效果。
5. 卡片下方的轻提示说明：再次提出相同内容会复用这张待确认卡，不新增一项。验证脚本实际调用复用路径，确认 request 数量和卡片数量均不增加。

「重新读取」和「取消操作」沿用现有卡片动作；取消也复用同一个 Dialog，并在原位置留下取消结果。

## 现有可见性链核验

当前生产源码已经支持 `release_manifest_update` 的原对话确认卡，不需要新增展示组件。

| 环节 | 当前实现与证据 |
| --- | --- |
| 后端 tool 返回 | `cross_workspace_action_tools.py` 的 `request_release_manifest_update` POST 到目标 action-requests；`tool_client.py` 原样返回成功响应文本；路由响应为 `{ "request": ... }` |
| ACP 消息归并 | `studioChatMessages.ts` 的 `groupToolCalls` 按 toolCallId 合并 title/status/output，`extractOutputText` 支持 completed rawOutput 文本块 |
| action 识别 | `studioAgentActionRequests.ts` 的 `ACTION_KINDS` 包含 `release_manifest_update`，并检查 request、target、status、payload hash 和 version |
| 严格回执校验 | `studioAgentActionReceipt.ts` 将 kind 映射到 `request_release_manifest_update`；`validActionReceipt` 要求 completed、匹配工具名、严格记录字段和有效期 |
| 原消息流渲染 | `StudioToolCallMessage.tsx:34-44` 在取得 action request 后，于同一 tool call 位置渲染 `StudioAgentActionRequestCard`，没有按 target 隐藏卡片的分支 |
| 权威读取与权限 | `StudioAgentActionRequestCard.tsx` 用当前会话的 `homeWorkspaceId` 经 full-session BFF 重读同一 request；target 当前角色影响确认/取消可用性，不决定卡片是否存在于原对话 |
| 现有 Dialog | `StudioAgentConfirmationDialog.tsx` 复用 `ConfirmDialog`，`studioAgentActionPresentation.ts` 已为该 kind 提供“保存发布清单 / 保存清单”和自然业务摘要 |

`verify.mjs` 第一项直接调用当前生产 `groupToolCalls` 与 `actionRequestFromToolCall`：合法 completed manifest 回执返回同一请求；failed、工具名不匹配、缺 owner/target/expires、坏 hash/version 和非 JSON 输出均返回 null。

### 对 #1663 未显示现象的结论

issue 描述的直接事实是“打开 Workspace A 后找不到确认卡”。当前实现把卡片锚定在发起请求的 Workspace B 原对话 tool output 中，并不存在把同一张卡复制到 Workspace A 消息流的逻辑。因此，**A 页面没有这张卡是现有消息归属的结果，不是 `StudioAgentActionRequestCard` 缺少 target 支持，也不是 target 权限把卡片隐藏。** 当前源码已满足用户确认的原 B 对话路径，不需要新增前端页面。

issue 未附当事 tool call 的 status、title、outputText 或会话消息记录，无法进一步断定原 B 对话中是否存在一条无效回执，以及它落入哪个拒绝分支。若实际会话连原 B 对话也没有业务卡，应先保存这些证据并逐项核对上述判据，不能用新增页面掩盖回执识别问题。

## 剩余生产问题与建议

可见性路径不需要生产 UI 修复。M119 survey 与当前服务源码仍支持以下后端问题：

1. **活动去重**：`studio_agent_action_requests.py:152-171` 只按 user/target/kind/idempotency key 查询既有请求，不同 key 的相同 payload 仍可生成多条 pending。建议在事务内按 user/target/kind/`payload_hash` 复用 pending + confirming，同时保留同 key 的终态回放和同 key 不同 payload 409；历史重复不通过自动确认或隐式清理处理。
2. **owner-only 写校验**：`confirm()` 在 `studio_agent_action_requests.py:370-375`、`cancel()` 在 `:447-452` 只对 authoring kinds 检查 `requested_by == 当前用户`，`release_manifest_update` 等旧 kind 仍主要依赖 target 授权。建议把 owner guard 覆盖 confirm、合法 confirmed replay 和 cancel，并进行旧 kind 兼容评审与真实 API 回归。M119 已用隔离探针复现 non-owner direct confirm 的写缺口。

后续 build 应聚焦这两组后端修复及真实 UI/E2E 回归，验证原 B 对话卡片可见、重复创建复用、owner/viewer/non-owner、撤权、409、双击/刷新和移动键盘；不需要新增 target collection 或展示页面。

## 键盘、移动与长内容

- Dialog 初始焦点位于主确认按钮，Tab / Shift+Tab 双向圈定；Escape、取消按钮和 backdrop 零效果关闭并恢复焦点。
- Enter、双击和异步回调均有在途守卫；busy 时按钮禁用，Escape/backdrop 不能关闭。
- 390px 下卡片与 Dialog 操作全宽且至少 44px 高，使用真实 tap/click 和 `elementFromPoint` 验证命中。
- 长 Workspace 名与发布输出使用 `min-width: 0` 和 `overflow-wrap: anywhere`，页面与 Dialog 无横向溢出。
- 页面没有新增 tab 列表、可见演练区或场景切换控件。

## 验证脚本独立场景

默认演示始终只有一张待确认卡。`verify.mjs` 通过脚本接口分别驱动以下独立场景，不把状态矩阵带入默认界面：

- 同 payload 复用，以及独立历史重复场景的保留边界。
- confirming、confirmed、cancelled、expired 和重复确认/刷新。
- owner viewer、non-owner、撤权、确认时撤权和 404。
- 确认/取消暂时失败重试，以及 409 最新内容再次人工确认。
- Agent 不可用、长 Workspace/操作内容、390px 移动、键盘、焦点和 busy。

## 浏览器证据与截图

`verify.mjs` 使用 **Playwright 1.61.1** 和真实 **Chromium 149.0.7827.55**，在 `file://` + `offline=true` 下执行 **20 项检查**：第一项为生产 ACP/action receipt 解析，其余覆盖最小原对话 UI、权限、去重、异常、键盘、移动和长内容。最终矩阵 **20/20 通过**，page error = 0、console error = 0、外部请求 = 0；9 次请求均为同目录本地文件读取，6 张最终截图均只包含原对话产品区域并已逐图检查。

| 文件 | 内容 |
| --- | --- |
| [`01-conversation-pending-1440.png`](screenshots/01-conversation-pending-1440.png) | 1440×900 原 B 对话内 target=A 的待确认卡 |
| [`02-confirmation-dialog-1440.png`](screenshots/02-confirmation-dialog-1440.png) | 现有统一确认 Dialog |
| [`03-conversation-confirmed-1440.png`](screenshots/03-conversation-confirmed-1440.png) | 原对话原位置完成结果 |
| [`04-dedup-reused-1440.png`](screenshots/04-dedup-reused-1440.png) | 同内容复用原卡片提示 |
| [`05-mobile-conversation-390.png`](screenshots/05-mobile-conversation-390.png) | 390×844 原对话卡片与 44px 操作 |
| [`06-mobile-dialog-390.png`](screenshots/06-mobile-dialog-390.png) | 390×844 统一确认 Dialog |

另运行现有 `StudioToolCallMessage`、`StudioAgentActionRequestCard`、adversarial currentness 和 action receipt follow-up 组件测试，**4 个文件 / 28 项全部通过**，覆盖真实业务卡、统一 Dialog、完成后的重放边界和权威结果。

## Quality Impact

- 改动仅在本目录，无生产运行面变化；临时依赖链接在验证后清理。
- 浏览器检查拦截脚本错误、console error 和外部请求；最终工作树只保留上述最小演示、验证与 6 张截图。
- 生产后端分片必须补真实 PostgreSQL/前端 E2E、独立对抗 review、Codex、`quality-gate` 与 `ui-release-acceptance`。用户批准本原型只表示原对话交互方向获认可，不代替这些验证。
