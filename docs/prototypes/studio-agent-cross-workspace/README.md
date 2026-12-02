# Studio Agent 跨 Workspace HTML 原型（#1569）

状态：**等待用户明确验收**。本目录只提供交互原型，不包含生产 UI、API 接线或真实业务副作用；验收前不进入生产实现。

## 打开方式

直接用浏览器打开 [`index.html`](index.html)。HTML 内联全部样式、图标和脚本，无需安装依赖或启动服务，也不会发起网络请求。

页面顶部的身份、角色、数据状态、重复提交和视口控件是**原型演练工具，不是生产 UI**。下方才是拟确认的 Studio Agent 界面。所有 workspace、发布包、request、job、hash 与 items 都是通用虚构数据。

## 建议验收路径

### 1. Workspace 发现与角色边界

1. 进入「Workspace 发现」，核对 Home 与 Target 的不同说明、每个 workspace 的 `effective_role` 和可用操作。
2. 点击 Target 的「读取」，查看只读 workflow 回执；viewer 的「发起请求」应禁用，editor 可发起请求。
3. 切换「当前用户 = 全局 admin」：应发现全部 workspace（含非成员），但 Target 仍没有直接 authoring、直接发布或自动确认入口。
4. 依次切换「数据状态 = 慢加载 / 空 target / 加载失败」，检查骨架屏、空结果与可重试错误。加载失败时只保留 Home 与错误卡，旧 target 角色、读取和请求按钮全部隐藏；未重载成功前，当前「Workspace 发现」、新对话、顶部 Share/Run 和对话输入都不能清除失败或创建请求。在错误态选择「正常」或点击重新加载，都会创建显式 refresh 事务并进入可观察的慢加载；事务期间所有背景入口保持锁定，重复 reload 不重置计时，只有该事务的成功回调才恢复 normal 与 target 操作。
5. 切换「目标实时角色 = 已撤权 / 目标不存在」，两种外部结果都应为 404，不额外泄露目标是否存在。

### 2. Share request → 完整会话人工确认

1. 进入「Share 人工确认」。请求卡应先处于 `awaiting_confirmation`，明确显示源/目标、请求时与当前权限、Package SHA-256、Manifest SHA-256、Request ID 和 idempotency key；此时尚未分享。
2. 点击「完整会话确认」，在原生 modal 对话框再次核对相同身份与哈希。背景控件不可聚焦或操作，Tab / Shift+Tab 只在对话框内循环，关闭后恢复原操作焦点。确认后才显示分享完成；确认框打开或确认在途时，数据状态、背景取消/刷新/发送等控件均禁用，集中事件守卫也会拒绝合成事件。在途时 Escape、backdrop 和返回均保持禁用。
3. 若 request 在确认期间被外部取消、替换或刷新，原型应保留对应结果或提示「本次确认已失效」，在首次失效时同步退役旧确认事务并关闭解锁，不得误显示 shared/running，也不得永久停留在确认中。随后立即 retry 并打开新 pending request 的确认框时，旧回调不得关闭新对话框或写入旧提示。
4. 点击顶部「重复请求」，应复用原 Request ID，并明确提示没有重复复制或生成第二条分享记录。已完成请求的确认按钮保持锁定，但 shared 的幂等重复仍可用。cancelled、denied、404 等终态的重复按钮必须禁用，直接调用或合成事件也同样拒绝；可改用「重新检查/重新发起」创建新 request。
5. 重新进入 Share，先保持 editor 创建请求，再把目标实时角色切为 viewer 后确认：应返回 403，且不执行分享。切为已撤权或目标不存在后确认：应返回 404，且不执行分享。
6. 「数据状态 = 发布包 404」应在创建请求前失败；先切为 viewer 再重新进入 Share，应直接提示只读且没有创建待确认记录。
7. 「取消请求」应在确认前进入 cancelled，零分享副作用；重新发起会生成新的 request/idempotency key，而不是复用已终结请求。

### 3. Run 两道人工确认

1. 进入「Run 两道确认」。第一道 `run_create` 卡片只申请生成计划，此时没有 items 预览，也没有目标 job。
2. 点击「确认并生成计划」。第一道 modal 与 Share 使用同一焦点隔离、背景动作守卫和异步失效恢复。第一道确认后只能进入 `planning`；正常场景约 1.2 秒后进入 `awaiting_confirmation`。在正常 planning 尚未完成时切为「慢 planning」，旧计时器会取消，继续等待而不自动推进；可点击「完成 planning（原型）」继续，切回正常则重新计时。
3. 核对 6 个通用 items 的两页预览、来源 Job、冻结参数和输入校验。翻页只改变查看位置，不改变 `Preview content SHA-256` 或 `items_total=6`。
4. 点击「确认并继续运行」。第二道 `run_expansion_resume` 对话框必须再次绑定同一 preview hash 与 items_total；确认后才显示 `run_2048` 继续执行。
5. 点击顶部「重复确认」，应幂等返回同一 run，不新增 items 或 jobs。第一道重复请求也只复用原 request，不重复 planning；cancelled/拒绝等终态则与 Share 一样禁止直接重复动作。
6. 在第二道确认前把目标实时角色切为 viewer，再确认：应返回 403，未恢复运行且未创建 job；切为撤权或不存在则对应 404。
7. 点击「后台任务」，核对 planning、awaiting_confirmation 与 running 的状态含义；后台任务页不能代替人工确认。

### 4. 移动与自然语言输入

- 「视口 = 移动 390px」或直接把浏览器缩到 390px：Workspace 收进抽屉，请求卡改为单列，主要操作在窄屏下全宽排列，items 表格只在自身容器内横向滚动，页面本身不应横向溢出。
- 输入框可直接发送自然语言示例：
  - `列出我能访问的 workspace，并说明权限`
  - `把标准内容处理包 v12 分享到区域运营`
  - `用标准内容处理包 v12 在区域运营运行 6 个条目`

## 视觉核对点

样式取自当前项目的 Studio Chat、权限确认卡、设置页卡片与 MUI 对话框，参考 `frontend/src/features/workflowStudio/chat/StudioChatPanel.module.css`、`StudioChatPermission.module.css`、`StudioChatComposer.module.css`、`frontend/src/pages/GlobalSettingsPage.module.css` 和 `WorkflowPublishReviewDialog.tsx`。

- 主按钮、描边按钮、危险按钮共用同一套高度、字号、边框与 6px 圆角，仅改变语义颜色；对话框按钮沿用 MUI 的 4px 圆角与较大点击区。
- 所有 icon + 文字按钮使用 `inline-flex`、`align-items: center`、固定 16–18px 图标和 6px 间距，保证水平中线对齐，不使用上下偏移修补。
- 请求卡操作区与分割线之间统一为 `margin-top: 12px`、`padding-top: 12px`、1px 浅分割线；按钮组内部间距为 8px。
- 对话输入区沿用 14px 圆角、浅描边与悬浮阴影；空、慢、错误、成功状态沿用当前项目的灰、琥珀、红、绿色语义。
- 界面只展示用户需要核对的内容身份与校验哈希，不展示存储路径、签名地址或内部对象结构。

## 已做渲染自查

使用项目现有 Playwright/Chromium 在 1440×1000 与 390×844 下实际渲染并点击通过：Workspace 正常/慢/空/错误、error→normal 后 150ms 内所有 Discover/新对话/composer/Share/Run 入口阻断、refresh 事务身份与重复 reload 规则、member/admin、Share 确认/取消/幂等/viewer/403/404/发布包 404、Run 两道确认/items 翻页/重复确认/权限降级、normal→slowPlanning 旧计时器取消、移动抽屉与页面溢出。真实键盘验证 Tab / Shift+Tab 焦点圈定、Escape/backdrop 行为与焦点恢复；合成 cancel/refresh/submit/duplicate 事件均被集中阻断，外部取消后 terminal 按钮和直接 duplicate 动作均拒绝，正常 shared/running 的重复仍幂等，异步失败分支关闭解锁且不误成功；Share/Run「外部取消/替换→立即 retry+open→旧回调触发」均保持新 request=pending、新 dialog 打开且旧提示不污染。浏览器 `pageerror` 为 0、外部请求为 0；可见 icon 按钮中线偏差不超过 1.1px，请求操作区间距按上述值断言通过。
