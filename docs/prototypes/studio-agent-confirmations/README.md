# Studio 目标 Workspace 操作确认中心原型（#1663 / #1639）

状态：**等待用户整体验收；批准前不进入生产 UI/API 实现，也不合并**。本目录只有离线 HTML/CSS/JavaScript、设计说明、可复现 Chromium 检查和最终截图；不修改生产代码、依赖、API、schema 或 migration。

- 目标页确认入口不可达与重复 pending：[#1663](https://github.com/LuciusCao/agent-legion/issues/1663)。
- 统一确认交互：[#1639](https://github.com/LuciusCao/agent-legion/issues/1639)。
- 既有任务式创作与统一确认原型：[studio-cross-workspace-authoring](../studio-cross-workspace-authoring/README.md)。
- 当前共享组件：[ConfirmDialog.tsx](../../../frontend/src/components/ConfirmDialog.tsx)、[ConfirmDialogActions.tsx](../../../frontend/src/components/ConfirmDialogActions.tsx) 和 [useConfirmDialogSubmit.ts](../../../frontend/src/components/useConfirmDialogSubmit.ts)。

## 打开与复现

直接打开 [`index.html`](index.html)，无需启动服务或构建：

```bash
open docs/prototypes/studio-agent-confirmations/index.html
```

从 worktree 根运行真实 Chromium 检查并重新生成全部截图：

```bash
node docs/prototypes/studio-agent-confirmations/verify.mjs
```

脚本默认引用仓库现有 `frontend/node_modules/@playwright/test`。tower worktree 未安装前端依赖时，可显式指向同一源码基点、已安装依赖的 checkout：

```bash
PLAYWRIGHT_MODULE=/path/to/agent-legion/frontend/node_modules/@playwright/test/index.mjs \
  node docs/prototypes/studio-agent-confirmations/verify.mjs
```

页面只读取同目录的 HTML、CSS 和 JavaScript；没有外部字体、网络请求、生产写 API 或真实 Agent 调用。所有 Workspace、用户、对话、操作内容、时间和结果均为通用虚构数据。composer 只追加一条明确的本地回复，不创建请求。

## 现状核验与原型边界

M119 零 diff survey 已确认：

- 不同 idempotency key 的相同 `payload_hash` 可以生成多条 pending；同 key replay 仍返回首条。
- 当前没有按 owner + target 查询的确认集合；目标 Studio 的卡片只来自原对话 tool output，现有浏览器覆盖也只有原 Home 路径。
- owner 可按 ID 读取请求；非 owner 的目标 editor 按 ID 读取为 404，但旧 kind direct confirm/cancel 存在 non-owner 写缺口。仅隐藏按钮不能修复此问题。
- 最小生产修复需要活动请求去重、owner-only confirm/replay/cancel、owner + target 集合及目标页深链接。本目录只验证交互方案，不把原型行为描述为已上线能力。

普通产品区不出现 request ID、payload/hash、version、confirmation key、Home/Target 字段名或协议动作。上述标识只用于本地 DOM 关联、URL 深链接和检查断言。普通用户看到的是「当前创作 Workspace」「当前页面」「原对话」「操作确认」和具体业务内容。

## 信息架构：目标页面级中心 + 原对话入口

### 目标 Studio 的操作确认中心

默认打开即为 **当前创作 = 内容策划 B、当前页面 = 课程生产 A**：

- 「操作确认」是课程生产 A 的 Studio 页面级导航，不嵌在某个选中会话、Agent Dock 或原对话 tool output 内。
- 集合只包含当前登录用户在当前页面 Workspace 发起的操作；与 Agent 会话的 Home、选中的会话和 Agent 是否可用无关。
- 顶栏同时表达当前创作与当前页面，正文再次说明处理操作不会切换当前创作。没有 Home 切换按钮，也没有把当前页面改写成会话 Home 的行为。
- 「待处理」包含 pending 与 confirming；「全部记录」保留全部历史；「已结束」包含 confirmed、cancelled、expired。没有批量选择、批量确认、自动确认或自动清理。

演练区可切换：

- `home=A / page=A`：同一 Workspace 仍使用相同中心、卡片和 Dialog。
- `无选中会话 / Agent 不可用`：顶栏明确显示两个状态，已有操作仍能读取、确认、取消和恢复。
- `长 Workspace 与操作内容`：桌面和移动都验证自然换行与无横向溢出。

### 原对话入口与可靠 origin 返回

点击当前请求的「查看原对话」进入内容策划 B 的「本地化发布准备」：

1. Agent tool output 卡与目标中心读取同一份本地权威请求对象；标题、内容、状态和效果计数一致。
2. 「在课程生产 A 中确认」深链接到目标 Studio 的同一请求并高亮，不创建副本。
3. origin 可靠时出现「返回本地化发布准备」，返回原对话后当前创作仍为 B，请求仍属于 A。
4. origin 不可靠的历史重复不显示返回原对话入口；请求不存在、非 owner 或撤权时也不借原对话泄露内容。
5. URL hash 仅承载原型深链接；浏览器前进/后退和刷新继续读取同一请求，普通 UI 不展示其内部标识。

## 同内容去重与历史重复

原对话中的「再次请求相同操作」用于演练同 payload 再创建：

- 优先复用现有的 pending/confirming 请求，在原位置显示「相同内容已经待确认」；总记录数不变。
- 用户再点「打开待确认项」进入目标 Studio 的同一请求，目标页显示复用提示。没有自动确认、自动取消或隐式 Home 切换。
- 数据集中刻意保留一项相同内容的较早 pending，以及 cancelled、expired 历史记录，用于呈现现有重复不会被新机制 silently 清理。
- 确认当前项后，较早 pending 和其他历史仍原样保留。历史项要处理时必须各自重新读取最新内容和权限；原型不提供整组处理。
- 如果已没有可复用的活动项，原型只提示让 Agent 根据最新内容重新提出，不在本地偷偷生成新记录。

生产实现时，同用户、target、kind、`payload_hash` 的活动去重必须在事务内完成，覆盖 pending + confirming，并保留同 idempotency key 的终态回放语义；不能靠前端先查后插。

## 状态与异常模型

| 场景 | 普通 UI 表达 | 可用动作与不变量 |
| --- | --- | --- |
| pending | 「待确认」状态卡，显示具体目标与操作内容 | owner 且目标可编辑时「查看并确认」「取消操作」；每次打开都权威单读 |
| confirming | 「确认中」，说明已收到确认、等待执行结果 | 只能重新读取，不能再次提交；重读到完成后恢复原结果 |
| confirmed | 「已完成」，显示原业务结果 | 「查看结果」与重复读取返回同一结果；无再次确认按钮，效果计数不增加 |
| cancelled | 「已取消」，明确没有执行 | 只读详情；不能确认旧记录；历史保留 |
| expired | 「已过期」，明确没有执行 | 只读详情；引导 Agent 根据最新内容重新提出 |
| 历史重复 | 「相同内容的较早记录」及保留说明 | 不自动确认、取消、过期或清理；逐项权威读取 |
| owner + viewer | 自己的记录与详情仍可读 | 确认、取消禁用并说明「仅可查看」；不能靠发起者身份绕过目标角色 |
| non-owner + target editor | 集合中没有他人的请求；按 ID 深链接与不存在同形 | 不显示标题、内容、来源、状态或确认/取消入口 |
| 已撤权 | 「无法访问此 Workspace」 | 读取和写入都停止；重新检查不会自行恢复权限 |
| 确认时撤权 | Dialog 变为无业务细节的访问失败 | 本次零效果；关闭后中心进入相同访问状态 |
| 深链接 404 | 「找不到这项操作」 | 与无权限读取同形；可返回自己的集合，不自动新建替代项 |
| 暂时失败 | 自然语言说明本次未执行、选择仍保留 | Dialog 不丢失，busy 结束后可直接重试；确认与取消分别验证恢复 |
| 内容变化 409 | 「内容刚刚有更新」，显示最新「审核摘要.md」 | 第一次确认零效果；原 Dialog 展示最新权威内容，用户再次核对并点击后才执行 |

## 统一 ConfirmDialog 与状态卡

原型沿用 #1639 的「操作入口 → 统一确认 Dialog → 原位置结果/状态卡」路径，视觉对应现有 MUI `ConfirmDialog`：

- 标题、目标 Workspace、具体操作内容、影响范围和必要风险使用自然语言，不使用统一技术字段表。
- 确认与取消操作复用同一个 Dialog 骨架；终态详情也复用该骨架，但只提供关闭，不伪装成可重放动作。
- 普通确认按钮获得初始焦点；Tab 与 Shift+Tab 双向圈定。Escape、取消按钮和 backdrop 都是零效果关闭，焦点返回触发按钮；完成或取消后切到「全部记录」并高亮同一卡片，焦点回到新出现的「查看结果/详情」，不让结果瞬间从待处理列表中消失。
- Enter 在确认按钮上只提交一次；双击、连续 Enter 和异步回调都有在途守卫。busy 时两个操作禁用，Escape 与 backdrop 不能关闭。
- 409 和暂时失败在原 Dialog 内更新，不叠加第二层或第三层确认。
- 页面状态卡复用同一标题、状态色、摘要、来源、说明与操作区； confirmed 只读，confirming 只重读。

生产 React 实现应复用并补足共享 `ConfirmDialog` 的 `inFlight`、`disableEscapeKeyDown`、busy actions、`onExited` 焦点恢复与移动样式，而不是另写一套一次性对话框。

## 键盘、移动与长内容

- 三个筛选页签支持 Left/Right、Home、End；选中页签使用 roving `tabIndex`，面板以 `aria-labelledby` 关联。
- Dialog 有明确名称与描述，双向焦点圈定；busy 时焦点留在 Dialog，恢复后可继续操作。
- 390px 下卡片操作改为单列全宽，页签、按钮和 Dialog 操作均至少 44px 高；检查使用真实 tap/click 与 `elementFromPoint` 命中，不只看截图。
- 长 Workspace 名、操作摘要和 Dialog 内容使用 `min-width: 0` 与 `overflow-wrap: anywhere`；页面和 Dialog 均无横向溢出，长正文在自身内容区滚动。
- 页面没有自动聚焦选中会话、自动切换 Home 或把 Agent 不可用当作确认集合的错误。

## 建议人工验收路径

1. 默认页核对 home=B/page=A、两个 pending 相同内容、一个 confirming 和「不改变当前创作」说明。
2. 从当前请求打开原对话，再深链接回目标 Studio，随后返回原对话；观察两端状态一致。
3. 在原对话点「再次请求相同操作」，确认只出现复用提示，再打开原请求；记录总数不变。
4. 在目标页打开「查看并确认」，检查 Dialog 文案、Tab/Shift+Tab、Escape、backdrop 和焦点恢复；再确认一次，观察 confirming → confirmed。
5. 重新打开完成结果并刷新，确认没有重复效果；历史较早 pending 仍存在。
6. 在演练区依次检查 owner viewer、non-owner、撤权、404、暂时失败、409 和无会话/Agent 不可用。
7. 用 tabs 键盘切换全部记录与已结束，查看 confirmed/cancelled/expired；最后在 390px 真实点击主要路径和长内容场景。

演练区默认收起且位于产品区域之外；除明确命名截图外，最终图片均只截取 `#product`，不包含演练控件。

## 浏览器证据与截图

`verify.mjs` 使用项目现有 **Playwright 1.61.1** 驱动真实 **Chromium 149.0.7827.55**，在 `file://` + `offline=true` 下执行 **26 项检查**，覆盖上述主路径、状态、权限、冲突、键盘、焦点、双击/Enter、刷新幂等、390px 命中、长内容和无外部请求。最终矩阵 **26/26 通过**，page error = 0、console error = 0、外部请求 = 0；24 次请求均为同目录 HTML/CSS/JavaScript 本地读取，17 张最终截图已逐图检查。

| 文件 | 内容 |
| --- | --- |
| [`01-target-home-b-1440.png`](screenshots/01-target-home-b-1440.png) | 1440×900 默认 home=B/page=A 目标确认中心 |
| [`02-source-deep-link-1440.png`](screenshots/02-source-deep-link-1440.png) | 原对话 tool output 与目标 Studio 入口 |
| [`03-confirm-dialog-1440.png`](screenshots/03-confirm-dialog-1440.png) | 复用统一 ConfirmDialog 的自然业务确认 |
| [`04-confirmed-result-1440.png`](screenshots/04-confirmed-result-1440.png) | confirming 后的权威完成状态，历史 pending 保留 |
| [`05-history-duplicates-1440.png`](screenshots/05-history-duplicates-1440.png) | 全部记录中的 pending/cancelled/expired 历史重复 |
| [`06-confirming-1440.png`](screenshots/06-confirming-1440.png) | confirming 状态与仅重读动作 |
| [`07-dedup-reused-1440.png`](screenshots/07-dedup-reused-1440.png) | 同 payload 复用提示与同一待确认项 |
| [`08-owner-viewer-1440.png`](screenshots/08-owner-viewer-1440.png) | 发起者仅查看时可读详情、写操作禁用 |
| [`09-conflict-latest-1440.png`](screenshots/09-conflict-latest-1440.png) | 409 后原 Dialog 展示最新权威内容并重新确认 |
| [`10-offline-no-session-1440.png`](screenshots/10-offline-no-session-1440.png) | 无选中会话、Agent 不可用时中心仍可用 |
| [`11-revoked-1440.png`](screenshots/11-revoked-1440.png) | 撤权后的无写入访问状态 |
| [`12-not-found-1440.png`](screenshots/12-not-found-1440.png) | 深链接 404 的同形不可见反馈 |
| [`13-transient-error-1440.png`](screenshots/13-transient-error-1440.png) | 暂时失败零效果与原 Dialog 重试 |
| [`14-mobile-target-390.png`](screenshots/14-mobile-target-390.png) | 390×844 目标中心与 44px 操作 |
| [`15-mobile-dialog-390.png`](screenshots/15-mobile-dialog-390.png) | 390×844 Dialog、焦点与移动操作区 |
| [`16-mobile-long-history-390.png`](screenshots/16-mobile-long-history-390.png) | 390px 长 Workspace/操作内容及历史记录换行 |
| [`17-home-a-target-1440.png`](screenshots/17-home-a-target-1440.png) | home=A/page=A 的同一目标中心 |

## Quality Impact

### 本阶段实际范围

- 所有改动只在 `docs/prototypes/studio-agent-confirmations/`：静态页面、样式、脚本、README、`verify.mjs` 和最终 PNG。
- 无生产运行面、依赖或真实数据变化；浏览器上下文离线，检查拦截 console error、page error 和外部请求。
- 普通产品区不暴露内部标识；协议名只存在于独立演练说明和本 README 的安全契约部分。

### 后续生产实现必须满足

1. **后端活动去重**：事务内按 user/target/kind/`payload_hash` 复用 pending + confirming；同 key 不同 payload 仍 409，同 key 终态回放不被活动去重改写。历史重复不得通过自动确认或隐式清理消失。
2. **owner-only 写面**：confirm、合法 confirmed replay 和 cancel 都校验 `requested_by == 当前用户`，再检查 full-session、目标当前角色、payload/hash、CAS、TTL、confirmation key 和业务幂等；viewer 只读，non-owner/non-member/unknown 同形 404。
3. **目标集合与权威单读**：新增 full-session owner + target 列表，不按 Home/session 过滤；原对话和目标页都按同一 request ID 权威重读，确认前、执行前和结果恢复时重验身份、权限与状态。
4. **真实 UI/E2E**：覆盖 home=B/page=A、home=A/page=A、无会话/Agent 不可用、双入口与可靠 origin 返回、重复创建、刷新/跨 tab/双击、全部状态、撤权、404、409、取消恢复、移动和键盘；不能只断言数据库 pending 行存在。
5. **质量与验收门禁**：共享组件 Vitest、真实 PostgreSQL 集成、前端 E2E、独立对抗 review、Codex、`quality-gate` 与 `ui-release-acceptance` 全部完成后才进入发布判断。用户批准本静态原型仅表示交互方向获认可，不代替上述生产验证。
