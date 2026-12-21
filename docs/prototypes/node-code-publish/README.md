# 节点代码发布确认 HTML 原型（#1659）

状态：**等待维护者对提交 tip 做整体验收；批准前不进入生产 UI/API 实现**。本目录只有离线 HTML、可复现浏览器检查、设计说明和截图，不实现 `request_node_code_publish` 生产工具、服务端接口或前端组件。

## 打开与复现

直接用浏览器打开 [`index.html`](index.html)，或在 worktree 根目录运行：

```bash
open docs/prototypes/node-code-publish/index.html
```

HTML 内联全部样式、SVG 和脚本，无构建、无外部字体、无网络请求。Workspace A、Workflow A、节点 B/C/D、capability、版本、hash 和代码均为通用虚构数据。

从 worktree 根运行真实 Chromium 检查并重新生成截图：

```bash
node docs/prototypes/node-code-publish/verify.mjs
```

脚本使用项目已有的 `frontend/node_modules/@playwright/test`。依赖位于另一个 checkout 时，可用 `PLAYWRIGHT_MODULE=/absolute/path/to/frontend/node_modules/@playwright/test/index.mjs` 指定模块；不会安装新依赖。

## 核对依据

- [#1659](https://github.com/LuciusCao/agent-legion/issues/1659)：`request_node_code_publish` 只创建 pending request；full-session 用户审阅并确认后才发布。卡片必须覆盖目标、节点、capability、操作类型、当前/草稿版本与 hash、diff、风险、结果以及多节点独立请求。
- [#1639](https://github.com/LuciusCao/agent-legion/issues/1639) 及维护者反馈：发布入口直接出现在真实 Agent 对话中；统一「操作入口 → 一次确认 Dialog → 原位置结果」，不把业务操作藏进场景选择器，也不让内部协议字段主导普通路径。
- 既有原型：[Studio 任务式跨 Workspace 创作](../studio-cross-workspace-authoring/index.html) 与 [说明](../studio-cross-workspace-authoring/README.md)，沿用其 Studio 对话载体、动作卡、次生校验详情和独立演练区。
- 现行组件：[ConfirmDialog](../../../frontend/src/components/ConfirmDialog.tsx)、[WorkflowPublishReviewDialog](../../../frontend/src/features/workflowStudio/validation/WorkflowPublishReviewDialog.tsx)、[StudioAgentConfirmationDialog](../../../frontend/src/features/workflowStudio/chat/StudioAgentConfirmationDialog.tsx) 和 [EntityDraftPublishButtonView](../../../frontend/src/features/workflowStudio/chat/EntityDraftPublishButtonView.tsx)。原型保留其 busy 锁定、取消、焦点恢复、自然业务文案与「Agent 不能代替用户确认」语义。

## 默认验收路径

### 1. 单节点请求

1. 默认消息流直接出现「发布节点 B 的代码」，无需操作演练区。卡片标明 Workspace A、节点 B、capability `text.normalize` 和「节点代码发布」。
2. 卡片摘要为「当前 v3 → 待发布草稿 v4」。展开「查看版本与 hash」可核对双方完整 SHA-256 与确认绑定的 `expected_draft_hash`；技术值不占据主操作层。
3. 点击「查看代码差异」读取只读 diff。Escape 或「返回请求」关闭，焦点回到原按钮，版本和发布次数不变。
4. 点击「发布代码」打开统一确认 Dialog。取消、Escape 和 backdrop 都表示**暂不发布并返回对话**：请求仍待确认，当前生效 v3 不变，草稿仍可继续编辑。
5. 再打开并确认，卡片原位置显示已发布 v4 与新生效 hash；「查看发布结果」返回同一结果。刷新后结果保留，双击和演练区重复确认不会新增发布效果。

### 2. 多节点独立请求

1. 同一默认消息流继续向下即为节点 C、节点 D 两张独立卡片。每张卡有自己的 diff、版本/hash、风险、确认按钮和结果区域。
2. 确认节点 C 时，Dialog 明确本次只操作节点 C。成功后仅节点 C 变为 v8；节点 D 仍是待确认、当前生效 v2。
3. 页面没有「全部发布」或隐式整组确认入口。任一节点的取消、失败、冲突或成功都不替其他节点作决定。

### 3. Workflow 已更新但代码未发布

消息流尾部的琥珀色提醒明确：新任务使用 Workflow A v12，相关代码仍保持各自生效版本，代码不会随 Workflow 自动发布。提醒逐项列出仍有草稿的节点；「查看待发布代码」只滚动并聚焦到对应卡片，不打开确认、不发布。节点发布后，提醒清单同步减少。

## 异常、权限与安全状态

演练区位于产品区域之后且默认收起，只用于注入权限和确认时竞态；业务入口始终留在上方真实对话中。

| 演练 | 界面反馈 | 生效代码与草稿 |
| --- | --- | --- |
| `expected_draft_hash` 不匹配 | 首次确认提示内容变化，载入最新草稿版本/hash；用户复核后才可「确认最新草稿」 | 首次零发布；旧 hash 不会上线；最新草稿可编辑 |
| 草稿被替换 | 明确原草稿已替换、旧请求不能继续；卡片摘要、版本与只读 diff 同步到替换后的同一份内容 | 首次零发布；重新确认只发布已展示的新草稿 |
| capability 已变化 | 展示原请求与当前 capability，旧请求失效，确认按钮消失 | 零发布；当前代码不变，草稿保留并可编辑 |
| 请求已过期 | 过期反馈与「重新准备发布请求」入口；新请求仍需独立确认 | 零发布；草稿保留，重新准备本身不改变生效代码 |
| 暂时发布失败 | 原 Dialog 显示「暂时无法发布 / 重试发布」，也可取消返回 | 零发布；草稿与输入保留，恢复后可重试 |
| 确认前撤权 | 提示当前无法访问 Workspace A，禁止继续确认 | 零发布；当前代码与草稿均不变 |
| viewer | 可打开 diff 和版本详情；所有发布按钮禁用并给出统一原因 | 三个节点均为零发布 |
| 重复确认 | 已发布卡片的「查看发布结果」和演练区重复确认都返回原结果 | 双击、刷新、重复确认均不新增效果 |
| scoped token 直发 | 演练区明确拒绝，说明它只能创建待确认请求 | 当前 version/hash 不变，新增效果 0，不打开 Dialog |

pending、取消、过期、撤权、viewer、hash/capability 冲突和暂时失败都不会改变卡片中的当前生效 version/hash。所有失败与取消文案都明确草稿仍可继续编辑。

## 键盘、移动端与反馈

- 两个原生 modal `<dialog>` 都支持 Tab / Shift+Tab 双向焦点圈定、Escape、backdrop 和关闭后的焦点恢复。
- 发布在途时确认与取消禁用，Escape/backdrop 不关闭，标题保留焦点；完成后结果在原卡片与 Toast 反馈，并聚焦结果。
- 桌面使用 Studio 画布 + Agent 对话双栏；390px 下切换为单栏，卡片元信息与版本信息转单列，主要按钮和 Dialog 操作至少 44px 高。
- diff 只在自身容器内横向滚动，hash 任意换行；页面和产品容器均无横向溢出。
- 状态不只靠颜色：待确认、已发布、已过期、暂不可发布、仅查看以及错误/成功文字均直接呈现。

## 静态模拟边界

- 卡片代表 Agent 已通过 `request_node_code_publish` 准备好的 pending 请求；按钮代表 full-session 人工确认。原型没有该工具或 API 的生产实现。
- 发布、权限、TTL、hash/CAS、owner 和幂等均为离线状态模拟，不声称已验证服务端。localStorage 只保存本页的虚构结果，「重置原型」可清空。
- 版本/hash 详情用于确认 #1659 的身份核对要求；request ID、confirmation key、payload、审计字段等不进入正常用户路径。
- 「取消」在本原型中表示暂不发布并关闭本次确认，卡片仍可稍后继续；它不是 scoped token 或 Agent 撤销请求的通道。

## 浏览器证据

`verify.mjs` 在 `file://` + `offline=true` 下运行 **17 组检查**，覆盖默认单/多节点、diff、取消、双向焦点圈定、backdrop、busy 锁定、双击、刷新、重复确认、独立多节点结果、Workflow 提醒、hash 不匹配、草稿替换、capability 变化、过期、暂时失败、viewer、撤权、scoped token 和 390px 真实 tap/命中/溢出。最终结果为 **17/17 通过，`pageerror=0`、console error=0、外部请求=0**。

| 文件 | 内容 |
| --- | --- |
| [`01-single-pending-desktop.png`](screenshots/01-single-pending-desktop.png) | 默认单节点 pending 卡与可见发布入口 |
| [`02-code-diff-desktop.png`](screenshots/02-code-diff-desktop.png) | 只读代码 diff 与次生版本/hash 详情 |
| [`03-single-result-desktop.png`](screenshots/03-single-result-desktop.png) | 单节点发布结果和新生效 version/hash |
| [`04-multi-independent-desktop.png`](screenshots/04-multi-independent-desktop.png) | 节点 C 已发布、节点 D 仍待确认的独立结果 |
| [`05-workflow-reminder-desktop.png`](screenshots/05-workflow-reminder-desktop.png) | Workflow 已更新但代码未发布的提醒近景 |
| [`06-hash-mismatch-desktop.png`](screenshots/06-hash-mismatch-desktop.png) | hash 不匹配后的最新草稿复核 |
| [`07-capability-changed-desktop.png`](screenshots/07-capability-changed-desktop.png) | capability 变化使旧请求失效 |
| [`08-publish-error-desktop.png`](screenshots/08-publish-error-desktop.png) | 暂时失败、草稿保留与重试入口 |
| [`09-viewer-desktop.png`](screenshots/09-viewer-desktop.png) | viewer 可审阅、发布禁用 |
| [`10-mobile-single-390.png`](screenshots/10-mobile-single-390.png) | 390px 单节点卡与全宽发布按钮 |
| [`11-mobile-confirm-390.png`](screenshots/11-mobile-confirm-390.png) | 390px 统一确认 Dialog 与 44px 操作区 |
| [`12-mobile-multi-390.png`](screenshots/12-mobile-multi-390.png) | 390px 多节点独立结果 |

以上 12 张最终截图已逐张查看。

## Quality Impact

### 本阶段

改动仅在本目录，未修改生产 UI、API、schema/migration、依赖或真实服务。真实 Chromium 检查覆盖任务要求的全部状态与桌面/390px 交互；演练区的协议动作不会发网络请求，正常产品路径不出现协议操作按钮。

### 后续生产实现门禁

维护者批准本原型后，生产实现仍需独立任务和独立对抗 review、Codex、quality-gate 与 `ui-release-acceptance`。测试必须覆盖创建/确认时的 membership/role、owner、TTL、`expected_draft_hash`/CAS、capability、草稿替换、重复确认与跨 tab/刷新恢复；用 PostgreSQL/E2E 证明所有拒绝路径零副作用、结果与 `get_node_code` 的生效 version/hash 一致，并实测多节点互不隐式绑定及 Workflow 提醒不自动发布。
