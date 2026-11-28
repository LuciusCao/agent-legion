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
4. 依次切换「数据状态 = 慢加载 / 空 target / 加载失败」，检查骨架屏、空结果与可重试错误。加载失败时只保留 Home 与错误卡，旧 target 角色、读取和请求按钮全部隐藏；未重载成功前，顶部 Share/Run 场景和对话输入也不能绕过失败创建请求。点击刷新或重新加载可恢复。
5. 切换「目标实时角色 = 已撤权 / 目标不存在」，两种外部结果都应为 404，不额外泄露目标是否存在。

### 2. Share request → 完整会话人工确认

1. 进入「Share 人工确认」。请求卡应先处于 `awaiting_confirmation`，明确显示源/目标、请求时与当前权限、Package SHA-256、Manifest SHA-256、Request ID 和 idempotency key；此时尚未分享。
2. 点击「完整会话确认」，在对话框再次核对相同身份与哈希。确认后才显示分享完成；确认框打开或确认在途时，数据状态控件禁用，不能切入发布包 404 或替换当前 request，按钮和关闭渠道按在途状态锁定。
3. 点击顶部「重复请求」，应复用原 Request ID，并明确提示没有重复复制或生成第二条分享记录。已完成请求的确认按钮保持锁定。
4. 重新进入 Share，先保持 editor 创建请求，再把目标实时角色切为 viewer 后确认：应返回 403，且不执行分享。切为已撤权或目标不存在后确认：应返回 404，且不执行分享。
5. 「数据状态 = 发布包 404」应在创建请求前失败；先切为 viewer 再重新进入 Share，应直接提示只读且没有创建待确认记录。
6. 「取消请求」应在确认前进入 cancelled，零分享副作用；重新发起会生成新的 request/idempotency key，而不是复用已终结请求。

### 3. Run 两道人工确认

1. 进入「Run 两道确认」。第一道 `run_create` 卡片只申请生成计划，此时没有 items 预览，也没有目标 job。
2. 点击「确认并生成计划」。第一道确认后只能进入 `planning`；正常场景约 1.2 秒后进入 `awaiting_confirmation`。在正常 planning 尚未完成时切为「慢 planning」，旧计时器会取消，继续等待而不自动推进；可点击「完成 planning（原型）」继续，切回正常则重新计时。
3. 核对 6 个通用 items 的两页预览、来源 Job、冻结参数和输入校验。翻页只改变查看位置，不改变 `Preview content SHA-256` 或 `items_total=6`。
4. 点击「确认并继续运行」。第二道 `run_expansion_resume` 对话框必须再次绑定同一 preview hash 与 items_total；确认后才显示 `run_2048` 继续执行。
5. 点击顶部「重复确认」，应幂等返回同一 run，不新增 items 或 jobs。第一道重复请求也只复用原 request，不重复 planning。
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

使用项目现有 Playwright/Chromium 在 1440×1000 与 390×844 下实际渲染并点击通过：Workspace 正常/慢/空/错误及错误态请求阻断、member/admin、Share 确认/取消/幂等/viewer/403/404/发布包 404、对话框数据状态锁定与确认在途防死锁、Run 两道确认/items 翻页/重复确认/权限降级、normal→slowPlanning 旧计时器取消、移动抽屉与页面溢出。浏览器 `pageerror` 为 0；可见 icon 按钮中线偏差不超过 1.1px，请求操作区间距按上述值断言通过。
